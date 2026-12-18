from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


def render_deck(deck: Path, output: Path, *, timeout: float = 120, profiler=None) -> dict:
    """Render a copied input with an isolated LibreOffice profile."""
    t0 = time.monotonic()
    def run(cmd, **kwargs) -> Any:
        if profiler is None:
            return subprocess.run(cmd, **kwargs)
        return profiler.invoke(f"process.{cmd[0]}", subprocess.run, cmd, **kwargs,
                               classify=lambda v: "error" if v.returncode else "completed")

    output.mkdir(parents=True)
    for exe in ("soffice", "pdftoppm", "pdfinfo"):
        if not shutil.which(exe):
            return {"status": "error", "reason": f"缺少 {exe}", "pages": []}
    copied = output / "input.pptx"
    shutil.copyfile(deck, copied)
    try:
        profile = (output / "lo-profile").resolve().as_uri()
        cmd = ["soffice", f"-env:UserInstallation={profile}", "--headless",
               "--convert-to", "pdf", "--outdir", str(output), str(copied)]
        done = run(cmd, capture_output=True, text=True, timeout=timeout)
        (output / "conversion.log").write_text(done.stdout + done.stderr)
        pdf = output / "input.pdf"
        if done.returncode or not pdf.exists():
            raise RuntimeError("LibreOffice 未生成 PDF，详见 conversion.log")
        info = run(["pdfinfo", str(pdf)], capture_output=True, text=True,
                              check=True, timeout=15)
        page_count = next(int(line.split(":", 1)[1]) for line in info.stdout.splitlines() if line.startswith("Pages:"))
        run(["pdftoppm", "-png", "-r", "90", str(pdf), str(output / "page")],
                       capture_output=True, check=True, timeout=timeout)
        pages = sorted(output.glob("page-*.png"), key=lambda p: int(p.stem.split("-")[-1]))
        if len(pages) != page_count:
            raise RuntimeError("PDF 页数与截图数不符")
        return {"status": "pass", "reason": "最终 PPTX 已经独立转换 PDF 并逐页栅格化",
                "page_count": page_count, "pages": [str(p) for p in pages],
                "wall_s": round(time.monotonic() - t0, 3),
                "renderer": "LibreOffice -> PDF -> pdftoppm (90 DPI)"}
    except (subprocess.SubprocessError, OSError, RuntimeError, StopIteration, ValueError) as exc:
        return {"status": "error", "reason": f"{type(exc).__name__}: {exc}", "pages": [],
                "wall_s": round(time.monotonic() - t0, 3)}
