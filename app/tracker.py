"""Lightweight, zero-dependency IoU + centroid multi-object tracker.

Replaces the brittle 80px grid-bin track ID with frame-to-frame matching using
Intersection-over-Union (IoU) with a normalized centroid-distance fallback.
Runs cleanly on CPU with no extra native dependencies (free-tier Docker safe).
"""
import math
from dataclasses import dataclass, field


def bbox_iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    denom = area_a + area_b - inter
    return inter / denom if denom > 0.0 else 0.0


def bbox_center(box: list[float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


@dataclass
class _Track:
    track_id: str
    label: str
    bbox: list[float]
    last_frame_idx: int


@dataclass
class IoUTracker:
    iou_threshold: float = 0.20
    max_center_dist: float = 160.0
    max_missed_frames: int = 3
    _tracks: list[_Track] = field(default_factory=list)
    _counters: dict[str, int] = field(default_factory=dict)

    def update(self, frame_idx: int, detections: list[dict]) -> list[str]:
        """Assign persistent track IDs to detections in the current sampled frame.

        Each detection dict requires: {"label": str, "bbox": [x1, y1, x2, y2]}.
        Returns a list of track_ids aligned with `detections`.
        """
        # Drop stale tracks outside the gap window
        self._tracks = [
            t for t in self._tracks if (frame_idx - t.last_frame_idx) <= self.max_missed_frames
        ]

        assigned_track_ids: list[str] = []
        used_track_indices: set[int] = set()

        for det in detections:
            label = det["label"]
            box = det["bbox"]
            cx, cy = bbox_center(box)

            best_idx = None
            best_score = -1.0

            for idx, track in enumerate(self._tracks):
                if idx in used_track_indices or track.label.lower() != label.lower():
                    continue
                iou = bbox_iou(track.bbox, box)
                tcx, tcy = bbox_center(track.bbox)
                dist = math.hypot(cx - tcx, cy - tcy)

                if iou >= self.iou_threshold:
                    score = 1.0 + iou
                elif dist <= self.max_center_dist:
                    # Normalized proximity fallback for fast-moving objects across 2s gaps
                    score = 1.0 - (dist / self.max_center_dist)
                else:
                    continue

                if score > best_score:
                    best_score = score
                    best_idx = idx

            if best_idx is not None:
                track = self._tracks[best_idx]
                track.bbox = box
                track.last_frame_idx = frame_idx
                used_track_indices.add(best_idx)
                assigned_track_ids.append(track.track_id)
            else:
                next_num = self._counters.get(label.lower(), 0) + 1
                self._counters[label.lower()] = next_num
                tid = f"track-{label.lower().replace(' ', '_')}-{next_num:02d}"
                self._tracks.append(_Track(track_id=tid, label=label, bbox=box, last_frame_idx=frame_idx))
                used_track_indices.add(len(self._tracks) - 1)
                assigned_track_ids.append(tid)

        return assigned_track_ids
