"""Start Aurora against an already-initialized isolated local test database."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
API_PORT = 18781
UI_PORT = 3000


def frontend_available() -> bool:
    if os.environ.get('AURORA_BACKEND_ONLY', '').strip().lower() in {'1', 'true', 'yes'}:
        return False
    return (ROOT / 'frontend/node_modules/vite').is_dir()


def validate_config() -> str:
    url = os.environ.get('FORGE_DATABASE_URL', '')
    parsed = urlsplit(url)
    if (parsed.scheme != 'postgresql+asyncpg' or parsed.hostname not in {'localhost', '127.0.0.1'}
            or not re.fullmatch(r'/[A-Za-z0-9_]+_test', parsed.path) or parsed.query or parsed.fragment):
        raise ValueError('FORGE_DATABASE_URL must identify an isolated loopback PostgreSQL database ending in _test')
    if len(os.environ.get('FORGE_SECRET_KEY', '').strip()) < 32:
        raise ValueError('FORGE_SECRET_KEY must contain at least 32 characters')
    needs_node = frontend_available() or (ROOT / 'wa-engine/node_modules/express').is_dir()
    if needs_node and not shutil.which('node'):
        raise ValueError('Node.js is required when starting the frontend or WhatsApp engine')
    return url.replace('postgresql+asyncpg://', 'postgresql://', 1)


async def validate_database(url: str) -> None:
    import asyncpg
    connection = await asyncpg.connect(url, timeout=5)
    try:
        role = await connection.fetchrow('''SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolreplication
            FROM pg_roles WHERE rolname=current_user''')
        if not role or any(role.values()):
            raise ValueError('Database runtime role has elevated privileges')
        unsafe = await connection.fetchval('''SELECT EXISTS (
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind='r'
              AND (c.relowner=(SELECT oid FROM pg_roles WHERE rolname=current_user)
                   OR NOT c.relrowsecurity OR NOT c.relforcerowsecurity))
            OR EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname <> current_user
                       AND pg_has_role(current_user, r.oid, 'MEMBER'))''')
        count = await connection.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
        schema_marker = await connection.fetchval("SELECT obj_description('public'::regnamespace, 'pg_namespace')")
        if unsafe or count < 55 or schema_marker != 'Aurora CRM schema 0001':
            raise ValueError('Database schema or runtime role is not qualified')
    finally:
        await connection.close()


def port_is_free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(('127.0.0.1', port)) != 0


def wait_http(url: str, process: subprocess.Popen, expected_service: str | None = None) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('A service exited during startup')
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    if expected_service and json.load(response).get('service') != expected_service:
                        raise RuntimeError('Unexpected service responded on the API port')
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(.25)
    raise RuntimeError('A service did not become ready')


def main() -> int:
    processes: list[subprocess.Popen] = []
    try:
        dsn = validate_config()
        start_ui = frontend_available()
        if not port_is_free(API_PORT) or (start_ui and not port_is_free(UI_PORT)):
            raise RuntimeError('A required port is already in use; stop the other service before starting Aurora')
        asyncio.run(validate_database(dsn))
        env = os.environ.copy()
        env.update({'FORGE_CONFIG_FILE': '', 'FORGE_ENV': 'development', 'FORGE_AUTH_BACKEND': 'crm',
                    'FORGE_SESSION_COOKIE_SECURE': 'false',
                    'FORGE_ALLOWED_ORIGINS': env.get('FORGE_ALLOWED_ORIGINS') or f'http://127.0.0.1:{UI_PORT},http://localhost:{UI_PORT}',
                    'FORGE_BACKGROUND_TASKS_ENABLED': env.get('FORGE_BACKGROUND_TASKS_ENABLED', 'true'),
                    'FORGE_AURORA_EMAIL_AUTOSYNC_ENABLED': env.get('FORGE_AURORA_EMAIL_AUTOSYNC_ENABLED', 'true'),
                    'FORGE_STORAGE_LOCAL_ROOT': env.get('FORGE_STORAGE_LOCAL_ROOT') or str(ROOT / 'runtime/documents'),
                    'PYTHONPATH': str(ROOT / 'backend/src')})
        handoff = secrets.token_urlsafe(32)
        api_env = env | {'AURORA_LOCAL_LAUNCHER_HANDOFF': handoff}
        api = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'forge_backend.main:app', '--host', '127.0.0.1',
                                '--port', str(API_PORT), '--no-access-log'], cwd=ROOT / 'backend', env=api_env)
        processes.append(api)
        wait_http(f'http://127.0.0.1:{API_PORT}/health', api, 'forge-crm-backend')
        ui = None
        if start_ui:
            ui = subprocess.Popen(['node', str(ROOT / 'frontend/node_modules/vite/bin/vite.js'),
                                   '--host', '127.0.0.1', '--port', str(UI_PORT), '--strictPort'],
                                  cwd=ROOT / 'frontend', env=env)
            processes.append(ui)
            wait_http(f'http://127.0.0.1:{UI_PORT}/', ui)
            print(f'Aurora is ready at http://127.0.0.1:{UI_PORT}/', flush=True)
        else:
            print(f'Aurora backend is ready at http://127.0.0.1:{API_PORT}/ (headless backend-only mode)', flush=True)
        native_env = {key: value for key, value in os.environ.items()
                      if not key.upper().startswith("FORGE_") and key.upper() != "AURORA_LOCAL_LAUNCHER_HANDOFF"}
        native_env.update({"PHONE_ENGINE_RELAY_URL": f"ws://127.0.0.1:{API_PORT}/api/v1/phone/relay",
                            "WA_ENGINE_RELAY_URL": f"ws://127.0.0.1:{API_PORT}/api/v1/wa/relay",
                            "WA_ENGINE_API_BASE": f"http://127.0.0.1:{API_PORT}/api/v1"})
        phone_exe = ROOT / "phone-engine/dist/win-x64/PhoneEngine.exe"
        if os.name == "nt" and phone_exe.is_file():
            processes.append(subprocess.Popen([str(phone_exe)], cwd=phone_exe.parent, env=native_env | {"AURORA_LOCAL_LAUNCHER_HANDOFF": handoff}))
            print("PhoneEngine started; sign into your own CRM browser session if prompted.", flush=True)
        else:
            print("PhoneEngine: published Windows executable not available.", flush=True)
        if (ROOT / "wa-engine/node_modules/express").is_dir():
            processes.append(subprocess.Popen(["node", "src/server.js"], cwd=ROOT / "wa-engine", env=native_env))
            print("WhatsApp engine started; approve its connection from the local link page.", flush=True)
        else:
            print("WhatsApp: installed dependencies not available.", flush=True)
        # A native approval timeout or a disconnected device must not stop CRM.
        while api.poll() is None and (ui is None or ui.poll() is None):
            time.sleep(1)
        raise RuntimeError('The API or UI stopped unexpectedly')
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f'Aurora could not start: {type(exc).__name__}', file=sys.stderr)
        if isinstance(exc, (ValueError, RuntimeError)):
            print(str(exc), file=sys.stderr)
        return 1
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        for process in reversed(processes):
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == '__main__':
    sys.exit(main())
