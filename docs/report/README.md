# Report material (D1 and D2)

Shared folder for the 3–4 page PDFs. Each member adds their section and figures here, and
one person merges them into the PDF.

| File | Owner | What |
|---|---|---|
| `D1_remaining.md` | all | **What's left for D1, per member** (start here) |
| `nayab_part.md` | Member 1 | Data sources, preprocessing, validation, DVC/DagsHub, Prefect + monitoring |
| `dvc_dag.png` | Member 1 | `dvc dag` output (required screenshot) |
| `dvc_dag.txt` / `dvc_dag.md` | Member 1 | Same graph as plain text / Mermaid |
| *(Member 2)* | Member 2 | Models, metrics, ≥2 MLflow runs screenshot, registered model in **Staging** screenshot |
| `member3_problem_arch.md` | Member 3 | Problem + architecture (Figure 1) |
| `member3_part.md` | Member 3 | Repository and reproducibility (README, `.gitignore`, PR workflow + CI, reproduce steps); Member 3 also **compiles the PDF** |
| `D2_remaining.md` | all | D2 checklist per member |
| `member2_phase2.md` | Member 2 | D2: model serving and API |
| `nayab_part.md` §7–12, `monitoring_evidence.md`, `monitoring_diagram.*` | Member 1 | D2: history, drift monitoring, retraining hook |
| `member3_d2.md` | Member 3 | D2: containers, CI/CD, Hugging Face deployment, website |
| `architecture.svg` / `.png` | Member 3 | D2 architecture diagram |
| `D2_report.html` → `D2_report.pdf` | Member 3 | the compiled D2 PDF (see below) |
| `evidence/`, `*.jpg`, `*.png` | all | screenshots and raw logs used in the PDF |

Required in the PDF (from the D1 brief): repo + DagsHub/MLflow links, screenshots of ≥2 MLflow
runs, the registered model in Staging/Production, and `dvc dag`.

To regenerate the DAG text: `dvc dag > docs/report/dvc_dag.txt` (Mermaid: `dvc dag --md`).

To rebuild the D2 PDF after editing `D2_report.html` (Windows, Microsoft Edge):

```powershell
& "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --headless --disable-gpu --no-pdf-header-footer --print-to-pdf="$PWD\docs\report\D2_report.pdf" "$PWD\docs\report\D2_report.html"
eport\D2_report.pdf" "$PWD\docs
eport\D2_report.html"
```
