# iPhone Shortcuts for Forge CRM

Seven Shortcuts, each a one-time setup on your iPhone. None of them need
a jailbreak or any special access — just the Shortcuts app, which is
already on every iPhone.

Before starting any of these, get a login token: in the CRM, or by asking
whoever manages the backend for one. Every shortcut below needs:
- **API base URL** — e.g. `http://<your-backend-host>:8000/api/v1`
- **Token** — from `POST /auth/login`

Every "Get Contents of URL" action below needs, under **Headers**:
`Authorization` = `Bearer <your token>`

---

## 1. Texts → CRM (automatic)

Catches every incoming text and files it against the matching lead.

1. Shortcuts app → **Automation** tab → **+** → **Create Personal Automation**
2. Choose **Message**
3. Sender: leave it set to **Any Sender**
4. Turn **Notify When Run** off (so it runs silently)
5. Tap **Next** → **Add Action** → search "Get Contents of URL"
6. URL: `<base_url>/communications/inbound`
7. Method: **POST**
8. Headers: `Authorization: Bearer <token>`, `Content-Type: application/json`
9. Request Body → **JSON**, add fields:
   - `channel` = `sms`
   - `contact` = the shortcut's **Sender** variable (tap the blue chip, pick "Message" → "Sender")
   - `body` = the shortcut's **Message Content** variable
10. Tap **Done**
11. First time a text arrives, iOS may ask "Allow Forge Text Sync to run?" — tap **Always Allow**.

---

## 2. Emails → CRM

**You probably don't need this one.** If you connect your email account
to the CRM's mailbox feature (already built), it pulls in new emails on
its own — no Shortcut needed. Only build this if you specifically want a
faster, Shortcut-based path instead.

1. Automation tab → **+** → **Email**
2. Leave sender blank (any sender), or add specific ones
3. Add Action → "Get Contents of URL" → `<base_url>/communications/inbound`
4. Method POST, same headers as above
5. Body: `channel` = `email`, `contact` = Email **Sender Address**, `body` = Email **Message Body**

---

## 3. Morning follow-up list

Every morning, pulls today's follow-ups and shows them to you.

1. Automation tab → **+** → **Time of Day**
2. Pick a time, e.g. 8:00 AM, repeat **Daily**
3. Add Action → "Get Contents of URL" → `<base_url>/leads`
4. Method GET, Headers: `Authorization: Bearer <token>`
5. Add Action → "Get Dictionary from Input" (parses the JSON response)
6. Add Action → "Get Value for Key" → key `leads`
7. Add Action → "Repeat with Each" over that list
8. Inside the repeat: "If" → check the item's `followup` field is today's date
9. If true: "Add to Variable" (build up a text list of company + contact name)
10. After the repeat: "Show Notification" with that text list

(This one has more steps than the others — if it's fiddly, a simpler
version: skip the filtering and just show all leads' names, or ask me
for a screenshot-by-screenshot walkthrough when you're building it.)

---

## 4. Online/offline status

Matches your CRM presence to your phone's Focus mode.

1. Automation tab → **+** → **Focus**
2. Focus: pick **Work** (or whichever you use for business hours)
3. When: **Turns On**
4. Add Action → "Get Contents of URL" → `<base_url>/presence/heartbeat`
5. Method POST, Body: `state` = `online`
6. Repeat the whole automation a second time for **Turns Off** → `state` = `offline`

---

## 5. Screenshot → CRM

Take a screenshot, get asked which lead to save it to.

1. Automation tab → **+** → **Screenshot**
2. Add Action → "Ask for Input" → Text, prompt "Which lead? (type the ID, e.g. ns)"
3. Add Action → "Get Contents of URL" → `<base_url>/leads/[Provided Input]/documents`
   (tap "Provided Input" to insert the answer from step 2 into the URL)
4. Method POST
5. Request Body → **Form**, add a field named `file`, type **File**, value = the screenshot (the automation's own "Screenshot" input, from Shortcuts' Magic Variable)
6. Add another form field: `category` = `other`

---

## 6. Share any file to CRM

From Photos, Files, or Mail, hit Share → pick this shortcut.

1. Shortcuts app → **+** (new shortcut, not automation) → name it "Save to CRM"
2. Tap the shortcut's settings (ⓘ) → turn on **Show in Share Sheet**, accept Any type
3. Add Action → "Ask for Input" → Text, prompt "Which lead?"
4. Add Action → "Get Contents of URL" → `<base_url>/leads/[Provided Input]/documents`
5. Method POST, Form field `file` = **Shortcut Input** (the shared file)

---

## 7. Voice note → CRM

Say "Hey Siri, log a note," say what happened, it's saved.

1. Shortcuts app → **+** → name it "Log a note" (this becomes the Siri phrase)
2. Add Action → "Ask for Input" → Text, prompt "Which lead?"
3. Add Action → "Dictate Text" (this is what makes it voice-driven)
4. Add Action → "Get Contents of URL" → `<base_url>/leads/[Provided Input]/notes`
5. Method POST, JSON body: `text` = the **Dictated Text** variable

---

## If something doesn't work

Every action above is a normal Shortcuts action available on any iPhone
— nothing here needs a special app or jailbreak. If a step doesn't match
what you see on screen, it's almost always because Apple moved a menu in
a recent iOS update, not because the approach is wrong. Take a screenshot
of what you're stuck on and describe it — that's easier to fix than a
guess from a written description of what iOS is currently showing.
