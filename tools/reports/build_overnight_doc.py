"""Build docs/Necromancer Overnight Build.docx: what was changed and built on
the night of 2026-12-05, written for the owner to review the next morning.

    python tools/reports/build_overnight_doc.py

Numbers are read from the database and from git when the document is built,
so they cannot drift from what is actually there.
"""
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import flowcharts  # noqa: E402

OUT = ROOT / "docs" / "Necromancer Overnight Build.docx"
GREEN = RGBColor(0x2F, 0x5D, 0x48)
INK = RGBColor(0x1F, 0x2A, 0x24)
GREY = RGBColor(0x5B, 0x6B, 0x62)
FONT = "Calibri"
MONO = "Consolas"


# ---------------------------------------------------------------- facts

def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def facts() -> dict:
    c = sqlite3.connect(f"file:{(ROOT / 'data' / 'necromancer.db').as_posix()}?mode=ro", uri=True)
    q = lambda sql: c.execute(sql).fetchall()  # noqa: E731
    one = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
    f = {
        "repos": one("select count(*) from repos"),
        "status": dict(q("select status, count(*) from repos group by 1")),
        "embedded": one("select count(*) from repos where embedding_id is not null"),
        "domains": q("select name, repo_count, eligible_count, keywords from domains order by repo_count desc"),
        "assigned": one("select count(*) from repos where domain_id is not null"),
        "eligible": one("select count(*) from repos where status in ('MAINTAINED','COMPLETE')"),
        "eligible_assigned": one("select count(*) from repos where domain_id is not null and status in ('MAINTAINED','COMPLETE')"),
        "pick_days": one("select count(distinct date) from daily_feed"),
        "picks": one("select count(*) from daily_feed"),
        "scored": one("select count(*) from repos where quality_score is not null"),
        "legacy": one("select count(*) from repos where classified_by='legacy'"),
        "evidence": one("select count(*) from repos where evidence_fetched_at is not null"),
    }
    f["today_picks"] = q(
        "select r.full_name, r.language, r.stars, r.description from daily_feed d join repos r on r.id=d.repo_id "
        "where d.date=(select min(date) from daily_feed) order by d.rank")
    c.close()
    f["commits"] = [line.split(" ", 1) for line in git("log", "--reverse", "--format=%h %s", "checkpoint-2026-12-05..HEAD").splitlines()]
    f["head"] = git("rev-parse", "--short", "HEAD")
    draw = ROOT / "data" / "benchmark_draw_200.json"
    try:
        data = json.loads(draw.read_text(encoding="utf-8"))
        rows = data["rows"] if isinstance(data, dict) and "rows" in data else data
        f["benchmark_drawn"] = sum(1 for r in rows if isinstance(r, dict) and r.get("full_name"))
    except Exception:
        f["benchmark_drawn"] = None
    return f


# ---------------------------------------------------------------- docx helpers

class Doc:
    def __init__(self):
        self.d = Document()
        sec = self.d.sections[0]
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.2)
        sec.top_margin = sec.bottom_margin = Cm(2.0)
        normal = self.d.styles["Normal"]
        normal.font.name = FONT
        normal.font.size = Pt(11)
        normal.font.color.rgb = INK
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        normal.paragraph_format.space_after = Pt(6)
        normal.paragraph_format.line_spacing = 1.12
        for name, size, before, after in (("Title", 26, 0, 4), ("Heading 1", 18, 20, 8), ("Heading 2", 13.5, 14, 5), ("Heading 3", 11.5, 10, 3)):
            st = self.d.styles[name]
            st.font.name = FONT
            st.font.size = Pt(size)
            st.font.bold = name != "Title"
            st.font.color.rgb = GREEN
            st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
            st.element.rPr.rFonts.set(qn("w:ascii"), FONT)
            st.element.rPr.rFonts.set(qn("w:hAnsi"), FONT)
            st.paragraph_format.space_before = Pt(before)
            st.paragraph_format.space_after = Pt(after)
            st.paragraph_format.keep_with_next = True

    def _runs(self, p, text, size=None, color=None):
        """Write text into a paragraph. **bold** and `code` are understood."""
        import re

        for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text):
            if not part:
                continue
            if part.startswith("**"):
                r = p.add_run(part[2:-2])
                r.bold = True
            elif part.startswith("`"):
                r = p.add_run(part[1:-1])
                r.font.name = MONO
                r.font.size = Pt((size or 11) - 1)
                r._element.rPr.rFonts.set(qn("w:eastAsia"), MONO)
            else:
                r = p.add_run(part)
            if size and not part.startswith("`"):
                r.font.size = Pt(size)
            if color is not None:
                r.font.color.rgb = color
        return p

    def title(self, text, sub):
        self.d.add_paragraph(text, style="Title")
        p = self.d.add_paragraph()
        self._runs(p, sub, size=11.5, color=GREY)
        p.paragraph_format.space_after = Pt(14)

    def h1(self, text):
        self.d.add_paragraph(text, style="Heading 1")

    def h2(self, text):
        self.d.add_paragraph(text, style="Heading 2")

    def h3(self, text):
        self.d.add_paragraph(text, style="Heading 3")

    def p(self, text, **kw):
        return self._runs(self.d.add_paragraph(), text, **kw)

    def note(self, text):
        p = self._runs(self.d.add_paragraph(), text, size=10, color=GREY)
        p.paragraph_format.space_after = Pt(8)

    def bullets(self, items, style="List Bullet"):
        for item in items:
            p = self.d.add_paragraph(style=style)
            p.paragraph_format.space_after = Pt(3)
            self._runs(p, item)

    def steps(self, items):
        # Numbered by hand: Word's numbered style carries on counting from the
        # previous list anywhere in the document.
        for i, item in enumerate(items, 1):
            p = self.d.add_paragraph()
            p.paragraph_format.left_indent = Cm(1.27)
            p.paragraph_format.first_line_indent = Cm(-0.63)
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.tab_stops.add_tab_stop(Cm(1.27))
            self._runs(p, f"{i}." + chr(9) + item)

    def code(self, text):
        for line in text.strip("\n").split("\n"):
            p = self.d.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.left_indent = Cm(0.5)
            pPr = p._p.get_or_add_pPr()
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:color"), "auto")
            shd.set(qn("w:fill"), "F1F4F1")
            pPr.append(shd)
            r = p.add_run(line or " ")
            r.font.name = MONO
            r.font.size = Pt(9.5)
            r._element.rPr.rFonts.set(qn("w:eastAsia"), MONO)
        self.d.add_paragraph().paragraph_format.space_after = Pt(2)

    def table(self, header, rows, widths):
        t = self.d.add_table(rows=1, cols=len(header))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False

        def fill(cell, text, head=False):
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = 1.05
            self._runs(p, str(text), size=9.5)
            if head:
                for r in p.runs:
                    r.bold = True
                    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                tcPr = cell._tc.get_or_add_tcPr()
                shd = OxmlElement("w:shd")
                shd.set(qn("w:val"), "clear")
                shd.set(qn("w:color"), "auto")
                shd.set(qn("w:fill"), "2F5D48")
                tcPr.append(shd)

        for i, text in enumerate(header):
            fill(t.rows[0].cells[i], text, head=True)
        trPr = t.rows[0]._tr.get_or_add_trPr()
        rep = OxmlElement("w:tblHeader")
        rep.set(qn("w:val"), "true")
        trPr.append(rep)
        for row in rows:
            cells = t.add_row().cells
            for i, text in enumerate(row):
                fill(cells[i], text)
        for row in t.rows:
            for i, cell in enumerate(row.cells):
                cell.width = Cm(widths[i])
        self.d.add_paragraph().paragraph_format.space_after = Pt(4)

    def image(self, path, width_cm=16.2, caption=None):
        self.d.add_picture(str(path), width=Cm(width_cm))
        self.d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        if caption:
            p = self._runs(self.d.add_paragraph(), caption, size=9.5, color=GREY)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(10)

    def page_break(self):
        self.d.add_page_break()

    def save(self, path):
        self.d.save(str(path))


# ---------------------------------------------------------------- content

def build():
    from content_overnight import write  # the words live in their own file

    f = facts()
    charts = Path(tempfile.mkdtemp(prefix="necro-charts-"))
    imgs = {
        "pipeline": flowcharts.pipeline(charts),
        "contribution": flowcharts.contribution(charts),
        "site": flowcharts.site_modes(charts),
    }
    doc = Doc()
    write(doc, f, imgs)
    doc.save(OUT)
    print("wrote", OUT)


if __name__ == "__main__":
    build()
