"""Helpers for reading resume text and writing a tailored copy.

We never fabricate experience. Tailoring only:
  - rewrites the professional summary to foreground JD-relevant keywords
  - reorders/emphasizes existing bullet points that already exist in the resume
It will not invent skills, employers, or metrics that aren't in the source resume.
"""
from pathlib import Path
from docx import Document


def read_resume_text(path: Path) -> str:
    doc = Document(str(path))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def replace_summary_paragraph(src_path: Path, dest_path: Path, new_summary: str) -> None:
    """Copies the resume and replaces the text of the first paragraph found
    directly after a heading containing 'SUMMARY' with new_summary, preserving
    formatting of that paragraph's first run.
    """
    doc = Document(str(src_path))
    paragraphs = doc.paragraphs
    replaced = False
    for i, p in enumerate(paragraphs):
        if "SUMMARY" in p.text.upper() and i + 1 < len(paragraphs):
            target = paragraphs[i + 1]
            # clear existing runs, keep first run's style, set new text
            for run in target.runs[1:]:
                run.text = ""
            if target.runs:
                target.runs[0].text = new_summary
            else:
                target.add_run(new_summary)
            replaced = True
            break

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dest_path))
    if not replaced:
        # Not fatal - caller should log this so a human checks the output.
        raise ValueError("Could not locate a SUMMARY section to replace in resume")
