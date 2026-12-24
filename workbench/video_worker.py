from __future__ import annotations

import argparse
import base64
import json
import tempfile
from pathlib import Path


def run_asr(media_path: str, output_path: str, model_path: str, cpu_threads: int, max_duration: float) -> None:
    from faster_whisper import WhisperModel

    model = WhisperModel(
        model_path,
        device="cpu",
        compute_type="int8",
        cpu_threads=max(1, cpu_threads),
    )
    segments, info = model.transcribe(
        media_path,
        beam_size=1,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    rows = []
    for segment in segments:
        if segment.start >= max_duration:
            break
        rows.append(
            {
                "start": round(float(segment.start), 2),
                "end": round(min(float(segment.end), max_duration), 2),
                "text": segment.text.strip(),
            }
        )
    payload = {
        "language": info.language,
        "language_probability": round(float(info.language_probability or 0), 4),
        "duration": round(float(info.duration or 0), 2),
        "segments": rows,
    }
    Path(output_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def run_ocr(media_path: str, output_path: str, max_frames: int, vision_frames: int = 6) -> None:
    import cv2
    import numpy as np
    from rapidocr import RapidOCR

    cap = cv2.VideoCapture(media_path)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = frame_count / fps if fps > 0 else 0.0
    scan_step = max(2.0, duration / 120.0) if duration > 0 else 2.0
    scan_timestamps = []
    cursor = 0.0
    while cursor < duration and len(scan_timestamps) < 120:
        scan_timestamps.append(cursor)
        cursor += scan_step
    if duration > 0 and (not scan_timestamps or duration - scan_timestamps[-1] > scan_step * 0.4):
        scan_timestamps.append(max(0.0, duration - 0.05))

    def signature(frame):
        small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0].astype(np.float32) * (255.0 / 180.0)
        saturation = hsv[:, :, 1].astype(np.float32)
        value = hsv[:, :, 2].astype(np.float32)
        return hue, saturation, value, float(value.mean())

    def change_score(previous, current):
        prev_h, prev_s, prev_v, _ = previous
        cur_h, cur_s, cur_v, cur_mean_v = current
        hue_delta = np.abs(prev_h - cur_h)
        hue_delta = np.minimum(hue_delta, 255.0 - hue_delta)
        hue_weight = np.minimum(prev_s, cur_s) / 255.0
        raw = float(np.mean(hue_delta * hue_weight + np.abs(prev_s - cur_s) + np.abs(prev_v - cur_v)))
        if raw < 2.0 or cur_mean_v <= 0:
            return raw
        gain = min(1.85, max(1.0, 96.0 / max(40.0, cur_mean_v)))
        return raw * gain

    candidates = []
    previous_signature = None
    for timestamp in scan_timestamps:
        cap.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
        ok, scan_frame = cap.read()
        if not ok:
            continue
        current_signature = signature(scan_frame)
        score = change_score(previous_signature, current_signature) if previous_signature is not None else 0.0
        candidates.append({"time": timestamp, "score": round(float(score), 3)})
        previous_signature = current_signature

    max_frames = max(3, min(max_frames, len(candidates) or 3))
    selected_indices = set()
    minimum_separation = max(scan_step * 0.75, 1.5)
    change_budget = max_frames // 2
    uniform_slots = max_frames - change_budget
    targets = (
        [duration * index / max(1, uniform_slots - 1) for index in range(uniform_slots)]
        if uniform_slots > 1
        else [duration / 2]
    )
    for target in targets:
        nearest = min(range(len(candidates)), key=lambda index: abs(candidates[index]["time"] - target))
        selected_indices.add(nearest)
    ranked = sorted(range(1, len(candidates)), key=lambda index: candidates[index]["score"], reverse=True)
    for index in ranked:
        if len(selected_indices) >= max_frames:
            break
        timestamp = candidates[index]["time"]
        if candidates[index]["score"] < 5.0:
            break
        if all(abs(timestamp - candidates[chosen]["time"]) >= minimum_separation for chosen in selected_indices):
            selected_indices.add(index)
    for index in ranked:
        if len(selected_indices) >= max_frames:
            break
        selected_indices.add(index)
    selected_times = sorted(candidates[index]["time"] for index in selected_indices)
    vision_frames = max(1, min(vision_frames, len(selected_times) or 1))
    if len(selected_times) <= vision_frames:
        vision_indices = set(range(len(selected_times)))
    elif vision_frames == 1:
        vision_indices = {len(selected_times) // 2}
    else:
        vision_indices = {
            round(index * (len(selected_times) - 1) / (vision_frames - 1))
            for index in range(vision_frames)
        }
    engine = RapidOCR()
    rows = []
    frame_samples = []
    visual_metrics = []
    with tempfile.TemporaryDirectory(prefix="ocaml-ocr-") as temp_dir:
        for index, timestamp in enumerate(selected_times):
            cap.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000)
            ok, frame = cap.read()
            if not ok:
                continue
            height, width = frame.shape[:2]
            metric_frame = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
            hsv = cv2.cvtColor(metric_frame, cv2.COLOR_BGR2HSV)
            gray = cv2.cvtColor(metric_frame, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 70, 160)
            visual_metrics.append(
                {
                    "time": round(timestamp, 2),
                    "width": width,
                    "height": height,
                    "brightness": round(float(gray.mean()), 2),
                    "saturation": round(float(hsv[:, :, 1].mean()), 2),
                    "edge_density": round(float((edges > 0).mean()), 4),
                }
            )
            if index in vision_indices:
                scale = min(1.0, 512.0 / max(width, height))
                sample_frame = (
                    cv2.resize(frame, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
                    if scale < 1.0
                    else frame
                )
                sample_ok, sample_encoded = cv2.imencode(
                    ".jpg", sample_frame, [cv2.IMWRITE_JPEG_QUALITY, 75]
                )
                if sample_ok:
                    encoded_data = base64.b64encode(sample_encoded.tobytes()).decode("ascii")
                    frame_samples.append(
                        {
                            "time": round(timestamp, 2),
                            "width": int(sample_frame.shape[1]),
                            "height": int(sample_frame.shape[0]),
                            "data_url": f"data:image/jpeg;base64,{encoded_data}",
                        }
                    )
            encoded_ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
            if not encoded_ok:
                continue
            image_path = Path(temp_dir) / f"frame_{index:03d}.jpg"
            image_path.write_bytes(encoded.tobytes())
            result = engine(str(image_path))
            texts = []
            seen = set()
            if hasattr(result, "txts"):
                items = zip([None] * len(result.txts or ()), result.txts or (), result.scores or ())
            else:
                items = result or []
            for box, raw_text, score in items:
                clean = str(raw_text).strip()
                if float(score) < 0.55 or len(clean) < 2:
                    continue
                lowered = clean.lower()
                if "bilibili" in lowered or "youtube.com" in lowered:
                    continue
                if clean in seen:
                    continue
                seen.add(clean)
                texts.append(clean)
            if texts:
                rows.append({"time": round(timestamp, 2), "texts": texts})
    cap.release()
    payload = {
        "duration": round(duration, 2),
        "sampled_frames": len(selected_times),
        "frames_with_text": len(rows),
        "rows": rows,
        "frame_samples": frame_samples,
        "visual_metrics": visual_metrics,
        "sampling": {
            "mode": "adaptive_change_plus_uniform",
            "scanned_frames": len(candidates),
            "change_peaks": len(selected_indices) if not candidates else len([index for index in selected_indices if candidates[index]["score"] >= 5.0]),
            "scan_step_seconds": round(scan_step, 2),
        },
    }
    Path(output_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def run_probe(media_path: str, output_path: str) -> None:
    import av

    with av.open(media_path, mode="r", metadata_errors="ignore") as container:
        duration = float(container.duration / av.time_base) if container.duration else 0.0
        has_audio = bool(container.streams.audio)
        has_video = bool(container.streams.video)
        if duration <= 0:
            stream_durations = [
                float(stream.duration * stream.time_base)
                for stream in container.streams
                if stream.duration and stream.time_base
            ]
            duration = max(stream_durations, default=0.0)
    Path(output_path).write_text(
        json.dumps({"duration": round(duration, 2), "has_audio": has_audio, "has_video": has_video}),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    asr = subparsers.add_parser("asr")
    asr.add_argument("media_path")
    asr.add_argument("output_path")
    asr.add_argument("--model-path", required=True)
    asr.add_argument("--threads", type=int, default=2)
    asr.add_argument("--max-duration", type=float, default=3600)
    ocr = subparsers.add_parser("ocr")
    ocr.add_argument("media_path")
    ocr.add_argument("output_path")
    ocr.add_argument("--max-frames", type=int, default=16)
    ocr.add_argument("--vision-frames", type=int, default=6)
    probe = subparsers.add_parser("probe")
    probe.add_argument("media_path")
    probe.add_argument("output_path")
    args = parser.parse_args()
    if args.command == "asr":
        run_asr(args.media_path, args.output_path, args.model_path, args.threads, args.max_duration)
    elif args.command == "ocr":
        run_ocr(args.media_path, args.output_path, args.max_frames, args.vision_frames)
    else:
        run_probe(args.media_path, args.output_path)


if __name__ == "__main__":
    main()
