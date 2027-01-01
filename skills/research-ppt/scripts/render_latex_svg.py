from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class LatexRenderError(RuntimeError):
    pass


class EquationManifestError(ValueError):
    pass


def _run(command: list[str], *, cwd: Path) -> None:
    result = subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise LatexRenderError(
            f"command failed ({result.returncode}): {' '.join(command)}\n{detail}"
        )


def _tex_document(latex: str) -> str:
    return "\n".join(
        [
            r"\documentclass[preview,border=2pt]{standalone}",
            r"\usepackage{amsmath,amssymb}",
            r"\begin{document}",
            rf"\[\displaystyle {latex}\]",
            r"\end{document}",
            "",
        ]
    )


def render_manifest(manifest_path: Path, output_dir: Path) -> list[Path]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    equations = payload.get("equations")
    if not isinstance(equations, list) or not equations:
        raise EquationManifestError("manifest must contain a non-empty equations list")

    output_dir.mkdir(parents=True, exist_ok=True)
    rendered: list[Path] = []
    for equation in equations:
        equation_id = equation.get("id")
        latex = equation.get("latex")
        if not isinstance(equation_id, str) or not ID_PATTERN.fullmatch(equation_id):
            raise EquationManifestError(f"invalid equation id: {equation_id!r}")
        if not isinstance(latex, str) or not latex.strip():
            raise EquationManifestError(f"equation {equation_id!r} has no LaTeX source")

        with tempfile.TemporaryDirectory(prefix=f"research-ppt-{equation_id}-") as raw_dir:
            work_dir = Path(raw_dir)
            tex_path = work_dir / "equation.tex"
            tex_path.write_text(_tex_document(latex), encoding="utf-8")
            _run(
                [
                    "latex",
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    "-no-shell-escape",
                    tex_path.name,
                ],
                cwd=work_dir,
            )
            output_path = output_dir / f"{equation_id}.svg"
            _run(
                [
                    "dvisvgm",
                    "--no-fonts",
                    "--exact-bbox",
                    f"--output={output_path}",
                    str(work_dir / "equation.dvi"),
                ],
                cwd=work_dir,
            )
            png_path = output_dir / f"{equation_id}.png"
            _run(
                [
                    "magick",
                    "-background",
                    "none",
                    "-density",
                    "600",
                    str(output_path),
                    "-trim",
                    "+repage",
                    f"png32:{png_path}",
                ],
                cwd=work_dir,
            )
            rendered.append(output_path)
    return rendered


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render a research-ppt equation manifest as SVG files with PNG fallbacks."
    )
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    outputs = render_manifest(args.manifest.resolve(), args.output_dir.resolve())
    print(f"rendered {len(outputs)} LaTeX equations as SVG + PNG to {args.output_dir}")


if __name__ == "__main__":
    main()
