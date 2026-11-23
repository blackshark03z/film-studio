import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

class VideoProcessor:
    @staticmethod
    def get_video_info(video_path: Path) -> Dict[str, Any]:
        """Trích xuất thông tin video bằng ffprobe."""
        video_path = Path(video_path)
        if not video_path.exists():
            return {"valid": False, "error": "File không tồn tại"}

        cmd = [
            "ffprobe",
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration,r_frame_rate,codec_name:format=duration,size",
            "-of", "json",
            str(video_path)
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
            data = json.loads(res.stdout)
            streams = data.get("streams", [])
            fmt = data.get("format", {})
            if not streams:
                return {"valid": False, "error": "Không tìm thấy video stream"}

            stream = streams[0]
            width = int(stream.get("width", 0))
            height = int(stream.get("height", 0))
            dur_str = stream.get("duration") or fmt.get("duration", "0")
            duration = float(dur_str) if dur_str else 0.0
            size = int(fmt.get("size", 0))

            return {
                "valid": True,
                "width": width,
                "height": height,
                "duration": duration,
                "fps": stream.get("r_frame_rate", "24/1"),
                "codec": stream.get("codec_name", "unknown"),
                "size_bytes": size,
                "path": str(video_path)
            }
        except Exception as e:
            return {"valid": False, "error": str(e)}

    @staticmethod
    def extract_last_frame(video_path: Path, output_image_path: Path) -> bool:
        """Trích xuất khung hình cuối cùng của video ra file PNG làm ảnh tham chiếu start-frame."""
        video_path = Path(video_path)
        output_image_path = Path(output_image_path)
        output_image_path.parent.mkdir(parents=True, exist_ok=True)

        if not video_path.exists():
            return False

        # Dùng sseof -0.1 để tua nhanh đến 0.1s trước khi kết thúc video
        cmd = [
            "ffmpeg",
            "-y",
            "-sseof", "-0.1",
            "-i", str(video_path),
            "-update", "1",
            "-q:v", "2",
            str(output_image_path)
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            return output_image_path.exists() and output_image_path.stat().st_size > 0
        except Exception:
            return False

    @staticmethod
    def _concat_quote(path: Path) -> str:
        """One concat-demuxer list line: absolute forward-slash path in single quotes, each quote escaped."""
        clean = str(Path(path).resolve()).replace("\\", "/").replace("'", "'\\''")
        return f"file '{clean}'"

    @staticmethod
    def _run_merge_attempt(cmd: List[str], tmp_out: Path) -> Dict[str, Any]:
        """Run one ffmpeg attempt that writes ``tmp_out``; ok only for exit 0 + non-empty + probe-valid output."""
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as e:
            return {"ok": False, "error": str(e)}
        err = (proc.stderr or "")[-1200:]
        if proc.returncode != 0:
            return {"ok": False, "error": err or f"ffmpeg exit code {proc.returncode}"}
        if not tmp_out.exists() or tmp_out.stat().st_size <= 0:
            return {"ok": False, "error": err or "ffmpeg produced an empty output file"}
        info = VideoProcessor.get_video_info(tmp_out)
        if not info.get("valid"):
            return {"ok": False, "error": err or f"merged output failed probe: {info.get('error', 'invalid')}"}
        return {"ok": True, "info": info}

    @staticmethod
    def merge_project_videos(clips_list: List[Path], output_path: Path, reencode: bool = True) -> Dict[str, Any]:
        """Nối danh sách các video clips theo thứ tự thành một video hoàn chỉnh (ghi nguyên tử qua file tạm)."""
        valid_clips = [Path(p) for p in clips_list if Path(p).exists() and Path(p).stat().st_size > 0]
        if not valid_clips:
            return {"success": False, "error": "Không có clip hợp lệ để ghép"}

        output_path = Path(output_path)
        out_resolved = output_path.resolve()
        for c in valid_clips:
            if c.resolve() == out_resolved:
                return {"success": False, "error": f"Output trùng với clip đầu vào: {output_path}"}

        output_path.parent.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        temp_concat_txt = output_path.parent / f".{output_path.stem}.{token}.concat.txt"
        tmp_out = output_path.parent / f".{output_path.stem}.{token}.tmp{output_path.suffix or '.mp4'}"

        try:
            temp_concat_txt.write_text(
                "\n".join(VideoProcessor._concat_quote(c) for c in valid_clips), encoding="utf-8")
            head = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(temp_concat_txt)]
            copy_cmd = head + ["-c", "copy", str(tmp_out)]
            reencode_cmd = head + [
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", "fast",
                "-crf", "20",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(tmp_out),
            ]
            attempts = [("reencode_x264", reencode_cmd)] if reencode else [
                ("stream_copy", copy_cmd), ("reencode_x264", reencode_cmd)]

            last_error = "Lỗi khi chạy lệnh nối video FFmpeg"
            for mode, cmd in attempts:
                try:
                    if tmp_out.exists():
                        tmp_out.unlink()
                except Exception:
                    pass
                res = VideoProcessor._run_merge_attempt(cmd, tmp_out)
                if res["ok"]:
                    os.replace(tmp_out, output_path)
                    return {
                        "success": True,
                        "output_path": str(output_path),
                        "clips_count": len(valid_clips),
                        "total_duration": res["info"].get("duration", 0),
                        "size_bytes": output_path.stat().st_size,
                        "mode": mode,
                    }
                last_error = res["error"] or last_error
            return {"success": False, "error": last_error}
        except Exception as e:
            return {"success": False, "error": str(e)}
        finally:
            for leftover in (temp_concat_txt, tmp_out):
                try:
                    if leftover.exists():
                        leftover.unlink()
                except Exception:
                    pass

    @staticmethod
    def create_synthetic_test_clip(output_path: Path, duration_s: float = 3.0, text: str = "Test") -> bool:
        """Tạo clip test giả lập dùng cho kiểm thử tự động."""
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg",
            "-y",
            "-f", "lavfi",
            "-i", f"color=c=indigo:s=1280x720:d={duration_s}",
            "-f", "lavfi",
            "-i", "anullsrc=r=44100:cl=stereo",
            "-t", str(duration_s),
            "-vf", f"drawtext=text='{text}':fontsize=48:fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2",
            "-c:v", "libx264",
            "-c:a", "aac",
            "-shortest",
            str(output_path)
        ]
        try:
            # Nếu ffmpeg không hỗ trợ libfreetype thì fallback không dùng drawtext
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if not output_path.exists():
                fallback_cmd = [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", f"color=c=indigo:s=1280x720:d={duration_s}",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-t", str(duration_s),
                    "-c:v", "libx264", "-c:a", "aac", "-shortest",
                    str(output_path)
                ]
                subprocess.run(fallback_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            return output_path.exists() and output_path.stat().st_size > 0
        except Exception:
            return False
