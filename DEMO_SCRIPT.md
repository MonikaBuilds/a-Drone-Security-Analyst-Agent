# Aegis · Drone Security Analyst — 6.5-Minute Video Walkthrough Script

> **FlytBase PDF Split Requirement:** ~80% Live Demo (~5 min) · ~20% Engineering Process & AI Tooling (~1.5 min)  
> **Live App URL:** https://aegis-drone-security-analyst-sp7h.onrender.com  
> **Repo Branch:** https://github.com/MonikaBuilds/a-Drone-Security-Analyst-Agent  
> **Recording Tip:** Record your screen with **Loom**, **OBS Studio**, or **Windows Game Bar (`Win + G`)** with your microphone ON (the PDF explicitly notes unvoiced videos are rejected).

---

## 0:00 – 0:30 · Hook & Problem Overview *(Show Console tab)*
**Screen:** Open `https://aegis-drone-security-analyst-sp7h.onrender.com` on **`North Perimeter · Demo`**.

**Say:**
> "Hi Team FlytBase — I'm Monika, and this is **Aegis**, my zero-cost, open-source **Drone Security Analyst Agent**. The goal is to turn continuous video and telemetry from a docked security drone into structured, searchable evidence, real-time alerts, and an operator-friendly analyst assistant — without paying for any proprietary APIs."

---

## 0:30 – 1:45 · Live Moving Drone Video & YOLO11n CUDA *(Switch to `VisDrone Aerial · Moving Drone`)*
**Screen:** Click the top session dropdown → select **`VisDrone Aerial · Moving Drone`** → click **`▶ 30 FPS Video`**.

**Say:**
> "First, let's switch to a real, raw, unannotated moving aerial clip from the official **VisDrone2019-VID** dataset — 233 frames encoded into an 18.6-second H.264 patrol loop. As it plays, you're seeing live **YOLO11n** detections overlaid smoothly via `requestAnimationFrame` — cars, people, motorcycles, bicycles, and trucks tracked across frames using a custom pure-Python `IoUTracker`.
>
> Notice the single-line HUD summarizes dense detections cleanly (`person`, `car`, `motorcycle`) so the feed stays readable, and we only draw confidence labels on high-confidence detections to keep the frame uncluttered."

---

## 1:45 – 2:30 · Alerts Rail, Telemetry Sync & Clean Map *(Point to Alerts rail, Map, and Chart)*
**Screen:** Let playback hit an alert card (watch the amber highlight & red `LIVE` badge) → click **`Ack`** on one alert → click the **Expand (`⤢`)** icon on **Perimeter map**, then close it.

**Say:**
> "On the right, our rule engine turns frame detections into actionable alerts. Running raw tracking on dense VisDrone traffic initially caused over 160 repeated-sighting alerts — classic alert fatigue — so I consolidated them down to 5 clear, class-level alerts: car flow, motorcycle corridor, pedestrian activity, commercial truck, and cyclist lane.
>
> When playback crosses an alert frame, the card highlights with a live pulse and badge, and operators can **Ack** or **Dismiss** with a full append-only audit trail. Below the feed, the **Flight telemetry** cursor and **Perimeter map** track in sync. To be completely transparent: VisDrone clips don't include embedded GPS, so the Bayshore Boulevard coordinates and dock vector are **simulated telemetry** paired with real video."

---

## 2:30 – 3:15 · Curated Perimeter Demo & Evidence Search *(Switch to `North Perimeter · Demo`, then `Evidence` & `Alerts` tabs)*
**Screen:** Switch dropdown back to **`North Perimeter · Demo`** → click **`demo-f007` (Night Lot)** on the timeline → click **`Evidence`** tab → type `"garage"` or filter by `Car` → click a card to open the annotated Frame Detail modal.

**Say:**
> "Switching to **North Perimeter · Demo** shows the curated 7-waypoint perimeter patrol, including our **after-hours vehicle alert** at Night Lot inside the restricted `22:00–06:00 UTC` window. Under the **Evidence** tab, every frame is indexed in **SQLite WAL + FTS5** for instant full-text search across objects, zones, and descriptions. Clicking any capture opens the full annotated detail modal."

---

## 3:15 – 4:15 · Ask Aegis Analyst Drawer *(Click `Ask Aegis` button)*
**Screen:** Click **`Ask Aegis`** → click **`Objects seen`** → expand **`View verified sources`** → click one of the 4 inline frame thumbnail cards → then type or click **`Give me a one-sentence summary`**.

**Say:**
> "Now let's open **Ask Aegis**, our grounded security analyst drawer. Rather than sending raw video to a paid LLM, Aegis routes operator questions through typed, read-only SQLite tools — `count_objects`, `list_events`, `search_frames`, and `get_telemetry_summary`.
>
> Every answer cites real frame thumbnails you can click to inspect, plus a **View verified sources** disclosure showing exactly which tool runs grounded the response. Without a local Ollama server running, synthesis is deterministic — so it never hallucinates — and it supports optional local **Ollama** for free LLM phrasing."

---

## 4:15 – 4:45 · Report Tab & Zero-Cost Stack *(Click `Report` tab)*
**Screen:** Click **`Report`** tab → briefly highlight the KPI tiles, one-sentence summary, and Print / Save PDF button.

**Say:**
> "Finally, the **Report** tab generates a printable shift briefing straight from the database. The entire stack is 100% free and open source — FastAPI, SQLite FTS5, OpenCV, Ultralytics YOLO11n, Leaflet with OpenStreetMap, Chart.js, and Lucide icons — deployed via Docker on Render's free tier."

---

## 4:45 – 5:15 · Real Ground-Truth Evaluation *(Show your report table / talk over Report tab)*
**Say:**
> "One thing I'm especially proud of is measuring real accuracy instead of guessing. I evaluated off-the-shelf COCO **`yolo11n.pt`** against the **official human-labeled VisDrone2019-VID annotations** across 24 sampled frames at `IoU ≥ 0.50`:
> - **Overall:** `64.4%` precision, `46.7%` recall, `54.1%` F1 (`1,154` TP, `639` FP, `1,318` FN)
> - **Cars (incl. vans):** **`81.6%` precision**, `70.7%` recall
> - **People:** **`67.4%` precision**, `53.2%` recall
> - **Bicycles & motorcycles:** lower recall due to tiny crowded overhead boxes — making a **VisDrone-fine-tuned YOLO model** and a lightweight **VLM** for color/make attributes (`blue Ford F150`) clear next steps."

---

## 5:15 – 6:30 · Engineering Process & AI Tool Usage *(20% Rubric — Briefly show VS Code / Git log / terminal)*
**Screen:** Briefly show your repo README / `TECHNICAL_REPORT.md` / `git log --oneline` or `tests/` running (`12/12 OK`).

**Say:**
> "Briefly on how I built and directed this with AI tools: I started by auditing an earlier prototype against the assignment rubric, identifying major gaps — like missing FTS5 indexing, hand-coded `x//80` grid tracking, duplicate alerts, and simulated-only video. From there, I directed my AI coding assistant through focused iterations:
> 1. Replacing the brittle tracker with `IoUTracker` and adding 5 explainable rules plus an `event_audit` trail.
> 2. Wiring real **YOLO11n CUDA** inference and replacing fixed-camera footage with genuine **VisDrone2019-VID** drone video.
> 3. Catching real production bugs — like JavaScript `Number(null) === 0` zooming the map to Null Island, and Windows DB paths returning 404 on Linux Docker containers.
> 4. Rebuilding the UI in a clean Linear-minimal layout with a dedicated slide-over analyst drawer and **12 passing automated unit and API tests**.
>
> Thanks for watching — the live Render app, GitHub repository, and technical report with architecture diagrams and benchmarks are all linked in the submission."
