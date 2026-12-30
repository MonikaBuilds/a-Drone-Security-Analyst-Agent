# Aegis · Drone Security Analyst

## Executive summary

Aegis is a local-first prototype for reviewing drone video and telemetry together. It stores timestamped frame evidence, optional YOLO object detections, telemetry readings, derived investigation events, and source labels in SQLite. An analyst can search the evidence, ask follow-up questions, review a timeline, and generate a shift report from stored data.

This workspace has not been publicly deployed. There are no hosting credentials in the environment. Docker and local launch instructions are included; the PDF assignment's public deployed link and narrated screen recording still require a hosting destination and the operator's own voice. The attached assignment asks for a short feature spec, architecture, prototype, indexing, tests, a report, and public submission links. The feature spec is in `FEATURE_SPEC.md`.

## Architecture

```mermaid
flowchart LR
  V[Uploaded video] --> S[OpenCV sampler]
  S --> M{YOLO weights configured?}
  M -->|yes| D[Object detections and approximate track IDs]
  M -->|no| U[Unclassified frame metadata]
  D --> I[SQLite evidence index]
  U --> I
  T[Telemetry API / simulator] --> A[Range and missing-data checks]
  A --> I
  I --> R[Repeated-sighting correlation]
  R --> E[Events with rule, risk and frame IDs]
  I --> Q[Keyword retrieval and deterministic chat]
  E --> Q
  I --> W[FastAPI dashboard and report]
```

The frame row is the join point for objects, telemetry context and the video image. Event rows retain the triggering rule, severity, bounded risk score, session, source, location and JSON frame references. SQLite indexes timestamps and object labels. API handlers validate supported file types, upload size and session IDs.

## Prototype behavior

- The initial patrol is tagged `simulated`. Its object labels and telemetry are sample records for exercising the UI; they are not model output.
- Video upload samples frames at two-second intervals and stores JPEGs and video-relative timestamps. This workspace runs Ultralytics YOLO26n on CPU with COCO pretrained weights. An inference smoke test using the public Ultralytics bus sample found bus and person detections across three sampled frames. This validates integration only; the sample is not representative site footage and does not measure field performance.
- Track IDs are approximated from object class and coarse image position. This can merge or split identities and is not a robust multi-object tracker.
- Repeated observations produce an evidence-backed event. Duplicate suppression is per session, rule class and object label. Events explicitly state that repeated sightings do not establish intent.
- Telemetry preserves the provided timestamp and values, flags missing GPS and out-of-range altitude/speed, and associates the current reading with the most recent frame.
- Chat and reports query SQLite directly. They identify observation counts as frame detections rather than unique physical objects. Search is keyword-based; there is no embedding model or external LLM credential configured.

## Validation performed

`python -m unittest discover -s tests -v` passes two checks: seeded observations remain labelled simulated and their existing incident is not duplicated; abnormal telemetry is retained with missing-GPS, altitude and speed anomaly flags. `python -m compileall -q app tests` passes. `node --check static/app.js` passes when Node is available.

The live HTTP endpoints, sampled frame upload, model status, and YOLO detections were exercised locally. Unit tests pass. No site footage or real drone telemetry was available, so model precision/recall on property conditions is unmeasured.

## Limits and next steps

1. Benchmark YOLO26n on representative site footage; add detection threshold and zone configuration through a validated settings UI.
2. Replace coarse position tracks with a tested multi-object tracker and evaluate visit re-identification errors.
3. Add asynchronous video jobs, a queue, object storage, retention controls, authentication and audit logging for deployment.
4. Add vector embeddings or a vision-language model for semantic frame search and richer captions, keeping returned evidence IDs mandatory.
5. Add rule tests for restricted zones and loitering only after zone geometry and safe operational thresholds are supplied.

## AI and tooling disclosure

This implementation was authored in the coding assistant workspace. No external LLM or hosted vision service is configured. YOLO26n is a real local pretrained detector; its smoke test used a public Ultralytics sample, not property footage. The demo patrol remains labelled simulated, and chat is deterministic and grounded in SQLite records.
