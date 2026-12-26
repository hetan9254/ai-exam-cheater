# ExamWatch

AI-assisted exam invigilation. Detects people in a video or webcam feed, draws pose
skeletons, and flags behaviour (head turned, leaning, hand on sleeve) for a human to review.

- **Frontend:** plain HTML/JS, MediaPipe Pose (runs in the browser; video is not uploaded)
- **Backend:** Flask + SQLite (sessions, flags, cropped snapshots, review, CSV export)

## Run

    pip install -r requirements.txt
    APP_PASSWORD=choose-one python app.py

Open http://localhost:5000 (any username, your password).
On Windows PowerShell: `$env:APP_PASSWORD="choose-one"; python app.py`

The browser needs internet access to download the pose library and model.
Camera access works on localhost or HTTPS only.

## AI features

| Feature | How it works | Needs API key |
|---|---|---|
| Pose and phone detection | Pretrained neural networks (MediaPipe Pose, EfficientDet-Lite0) in the browser | No |
| Copied answer check | NLP: shared 4-word phrases between typed answers | No |
| Plain-English search | Claude turns a question into a filter | Yes |
| Session report | Claude summarises the flags | Yes |

For the Claude features set `ANTHROPIC_API_KEY` (from console.anthropic.com; usage is billed).
`LLM_MODEL` overrides the default `claude-haiku-5-5`. Flag data and reviewer notes are sent to
the API; images are not. Keep student names out of notes. Never commit your key.

The answer check finds copied wording, not paraphrasing, and quoted textbook text also matches.
The phone model often misses small or partly hidden phones.

## IoT pager (ESP32)

`firmware/examwatch_pager` gives the invigilator a silent vibration on new flags and a button to
pause or resume flagging. Edit the Wi-Fi, server address and token in the sketch, then upload it
with the Arduino IDE (ESP32 board package). Start the server with:

    HOST=0.0.0.0 DEVICE_TOKEN=a-long-random-string APP_PASSWORD=choose-one python app.py

This is plain HTTP, so use a private network or your own hotspot, not shared exam Wi-Fi.
Open the dashboard on the server computer at http://localhost:5000. Keep the token out of GitHub.

## Privacy

Heads detected in saved snapshots are pixelated. A missed detection can leave a face visible.

## Long exams

There is no time limit: camera monitoring runs until you press **Stop**. Keep the computer
plugged in and the ExamWatch tab visible, because browsers pause hidden tabs. Watch free disk
space, as snapshots accumulate. The AI report covers only the first 500 flags of a session.

## Students and manual flags

Add each student's roll number, name, course and seat (saving the same roll number updates it).
During the exam press **Flag** next to a student and type the reason. It appears under Review and
reaches the register only after **Confirm**. Automatic flags are not linked to students
automatically, because there is no face recognition: enter the roll number when confirming.

## Malpractice register

Only a person can create a record: press **Confirm** on a flag and enter the roll number.
It is stored in the `malpractice` table of `examwatch.db` with the exam, time, remarks and
snapshot, and is kept if the session is deleted. Dismissing the flag or choosing
**Remove record** deletes it. Back up `examwatch.db`; do not upload it to GitHub.

## Keys

**Your own keys:** copy `.env.example` to `.env`, fill in the values and run `python app.py`.
`.env` is ignored by Git.

**Keys for other apps:** create them under **API keys** in the dashboard. Each has one permission
and an expiry date, can be revoked, and is stored only as a hash. Send it as `X-API-Key`.

| Permission | Request |
|---|---|
| Read register | `GET /api/v1/register` |
| Raise flags | `POST /api/v1/flags` with JSON `{"roll_no": "R-101", "reason": "..."}` |

A raised flag goes to the latest session and still needs a person to confirm it.
The student must already be in the student list. Use HTTPS outside a private network.

## Test

    pip install -r requirements-dev.txt
    pytest -q
    node --test tests/rules.test.mjs

## Limits

- A flag is **not proof of cheating**. Stretching, thinking or a disability can all trigger one.
- Pose detection is weakest for small, seated or overlapping people. Use a clear, front-facing
  view of a few students. It does not read notes or detect phones.
- Each student's first few seconds are treated as their normal posture.
- Student numbers can change if someone leaves the frame or swaps places.
- Thresholds are starting values that have not been tuned on real exam footage.

## Responsible use

Tell students they are being monitored, get any consent your law requires (India: DPDP Act),
never penalise on a flag alone, and delete sessions when no longer needed.
There is no face recognition. Use HTTPS if you host it beyond your own machine.
