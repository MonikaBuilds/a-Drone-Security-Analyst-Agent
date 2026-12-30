# Aegis feature spec

## Product value

Aegis helps a property operator review drone patrol evidence in one place. It pairs sampled video frames with available telemetry, applies explainable rules to repeated observations and abnormal flight readings, and gives every finding a timestamp and frame reference. It supports faster review; it does not determine intent or replace an operator.

## Key requirements

1. Ingest a local video or telemetry reading, preserve the source timestamp and source type, and persist searchable frame, object, event and telemetry records.
2. Correlate observations into explainable review events, with duplicate suppression and supporting frame references.
3. Answer analyst questions from indexed evidence, disclose missing model output and simulation, and provide a session summary with review actions.

## Operator flows

- **Review sample patrol:** Open Overview, inspect the simulated source badge and investigation timeline, ask a question, and open the daily report.
- **Add footage:** Upload a supported video. Aegis samples a frame every two seconds, keeps the image and video-relative time, and runs configured YOLO inference if weights are available.
- **Ingest live telemetry:** `POST /api/telemetry` with a known `session_id`, ISO timestamp, coordinates, altitude, speed and status. Invalid-range values are retained and flagged for review.
- **Investigate:** Search by object/event/time or ask natural-language questions. Responses link to stored frame IDs and times.

## Rule behavior

- Three or more observations of the same class and approximate image-position track in a session create a medium repeated-sighting event.
- Altitude outside 0–500 m, speed outside 0–40 m/s and missing GPS are stored as telemetry anomalies.
- Risk score is a configurable-rule score (bounded to 0–90), not a probability. The included alert is a pattern requiring review, not proof of wrongdoing.

## Data and operation

SQLite is the source of truth. Local upload images live below `data/uploads`. The video sampler is synchronous and intended for short prototype clips; a production service should queue jobs, separate inference workers, and use object storage for media. Detection and track confidence depend on configured local weights and video quality. Retrieval is keyword/metadata-based today; no vector store or external LLM is configured.
