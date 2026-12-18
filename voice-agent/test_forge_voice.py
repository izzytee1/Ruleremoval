"""Hardware-free checks for the local helper's recording lifecycle."""
import importlib.util
import http.client
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.modules.setdefault("sounddevice", types.ModuleType("sounddevice"))
spec = importlib.util.spec_from_file_location("forge_voice", Path(__file__).with_name("forge_voice.py"))
voice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(voice)


class EarLifecycleTests(unittest.TestCase):
    def make_ear(self):
        ear = voice.Ear()
        ear.listen(manual=True)
        ear.buf = [np.ones(voice.RATE, dtype=np.int16)]
        ear.listen(manual=True)  # finishing queues one recording
        return ear

    def test_cancel_invalidates_queued_recording(self):
        ear = self.make_ear()
        queued = ear.work.get_nowait()
        ear.cancel()
        self.assertNotEqual(queued[0], ear.generation)
        self.assertEqual(ear.state, "idle")
        ear.listen(manual=True)
        self.assertEqual(ear.state, "manual")
        self.assertNotEqual(queued[0], ear.generation)

    def test_cancel_during_transcription_drops_intent(self):
        ear = self.make_ear()
        generation, _mode, purpose, source, audio = ear.work.get_nowait()
        started = threading.Event()
        release = threading.Event()
        events = []

        def transcribe(_audio):
            started.set()
            self.assertTrue(release.wait(2))
            return "call Jane"

        with patch.object(voice, "transcribe", transcribe), patch.object(voice, "understand", return_value={"tool": "make_call", "args": {}}), patch.object(voice.hub, "send", events.append):
            worker = threading.Thread(target=ear.handle, args=(purpose, source, audio, generation))
            worker.start()
            self.assertTrue(started.wait(2))
            ear.cancel()
            release.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(ear.state, "idle")
        self.assertFalse(any(event.get("type") == "intent" for event in events))

    def test_helper_http_and_event_contract(self):
        ear = voice.Ear()
        with patch.object(voice, "ear", ear):
            server = voice.ThreadingHTTPServer(("127.0.0.1", 0), voice.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            control = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            events = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            headers = {"Origin": "http://localhost:5173", "Content-Type": "application/json"}
            try:
                control.request("POST", "/arm", body='{"on":true}', headers={"Content-Type":"application/json"})
                denied = control.getresponse()
                self.assertEqual(denied.status, 403)
                denied.read()
                control.request("POST", "/arm", body='{}', headers=headers)
                denied = control.getresponse()
                self.assertEqual(denied.status, 409)
                denied.read()
                control.request("GET", "/status", headers=headers)
                response = control.getresponse()
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(response.read())["ok"])
                control.request("POST", "/session", body=json.dumps({"api_base": "https://outside.example/api/v1", "client_id": "wrong"}), headers=headers)
                self.assertEqual(control.getresponse().status, 403)
                control.request("POST", "/session", body=json.dumps({"api_base": "http://localhost:5173/api/v1", "client_id": "first"}), headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertFalse(voice.crm_session["api"])
                control.request("POST", "/arm", body='{"on":false,"client_id":"first"}', headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertFalse(ear.armed)
                control.request("POST", "/speak", body='{"text":"test","client_id":"wrong"}', headers=headers)
                self.assertEqual(control.getresponse().status, 409)
                control.request("GET", "/events", headers=headers)
                denied = control.getresponse()
                self.assertEqual(denied.status, 403)
                denied.read()
                events.request("GET", "/events?client_id=first", headers=headers)
                stream = events.getresponse()
                self.assertEqual(stream.status, 200)
                self.assertIn(b'"state": "idle"', stream.fp.readline())
                control.request("POST", "/listen", body='{"purpose":"command","manual":true,"client_id":"first"}', headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertEqual(ear.state, "manual")
                control.request("POST", "/session", body=json.dumps({"api_base": "http://localhost:5173/api/v1", "client_id": "second"}), headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertEqual(ear.state, "idle")
                control.request("POST", "/listen", body='{"purpose":"command","manual":true,"client_id":"first"}', headers=headers)
                self.assertEqual(control.getresponse().status, 409)
                control.request("POST", "/cancel", body='{"client_id":"first"}', headers=headers)
                self.assertEqual(control.getresponse().status, 409)
                control.request("POST", "/listen", body='{"purpose":"command","manual":true,"client_id":"second"}', headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertEqual(ear.state, "manual")
                control.request("POST", "/cancel", body='{"client_id":"second"}', headers=headers)
                self.assertEqual(control.getresponse().status, 200)
                self.assertEqual(ear.state, "idle")
            finally:
                control.close()
                events.close()
                server.shutdown()
                server.server_close()

    def test_transcription_relay_and_local_fallback(self):
        audio = np.ones(voice.RATE, dtype=np.int16)
        with patch.dict(voice.crm_session, {"api": "https://crm.example.test/api/v1"}), patch.object(voice, "relay", return_value={"text": "find Jane"}) as relay:
            self.assertEqual(voice.transcribe(audio), "find Jane")
            self.assertEqual(relay.call_args.args[0], "transcribe")
        with patch.dict(voice.crm_session, {"api": "https://crm.example.test/api/v1"}), patch.object(voice, "GROQ_API_KEY", ""), patch.object(voice, "relay", side_effect=TimeoutError), patch.object(voice, "local_transcribe", return_value="local words"):
            self.assertEqual(voice.transcribe(audio), "local words")

    def test_no_speech_releases_manual_recording(self):
        ear = voice.Ear()
        ear.listen(manual=True)
        with patch.object(voice.time, "time", return_value=ear.started + voice.MANUAL_NO_SPEECH + 1):
            ear.feed(np.zeros(voice.BLOCK, dtype=np.int16))
        self.assertEqual(ear.state, "idle")

    def test_worker_error_releases_busy_state(self):
        ear = self.make_ear()
        events = []
        with patch.object(voice, "transcribe", side_effect=TimeoutError("speech timed out")), patch.object(voice.hub, "send", events.append):
            threading.Thread(target=ear.run_worker, daemon=True).start()
            deadline = time.monotonic() + 2
            while ear.state != "idle" and time.monotonic() < deadline:
                time.sleep(0.005)
        self.assertEqual(ear.state, "idle")
        self.assertTrue(any(event.get("type") == "error" for event in events))

    def test_supported_crm_tools_are_available_online_and_offline(self):
        tools = {item["function"]["name"] for item in voice.TOOLS}
        self.assertIn("send_whatsapp", tools)
        self.assertIn("start_cascade", tools)
        self.assertEqual(voice.keyword_intent("WhatsApp Jane saying Hello")["tool"], "send_whatsapp")
        self.assertEqual(voice.keyword_intent("Start cascade for Jane")["tool"], "start_cascade")


if __name__ == "__main__":
    unittest.main()
