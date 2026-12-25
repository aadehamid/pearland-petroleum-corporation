#!/usr/bin/env python3
"""Tests verifying PPC-DECK-001 (HTML + PPTX) determinism, sync, structure, and clear-writing rules."""
from __future__ import annotations

import hashlib
import io
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pptx import Presentation

from scripts import build_newcomer_deck, build_program_build_log

PPC_ROOT = Path(__file__).resolve().parent.parent

BANNED_AI_WORDS = (
    "delve",
    "crucial",
    "pivotal",
    "intricate",
    "tapestry",
    "testament",
    "underscore",
    "showcase",
    "foster",
    "garner",
    "enhance",
    "interplay",
    "vibrant",
    "additionally",
    "world-class",
    "state-of-the-art",
    "seamlessly",
    "utilize",
    "leverage",
    "facilitate",
    "commence",
    "substrate",
    "bedrock",
    "scaffolding",
    "paradigm",
    "flywheel",
)


class TestNewcomerDeck(unittest.TestCase):
    def test_deck_html_and_pptx_in_sync_and_drift_fails_closed(self) -> None:
        self.assertTrue(build_newcomer_deck.check_deck())
        proc = subprocess.run(
            [sys.executable, "scripts/build_newcomer_deck.py", "--check"],
            cwd=PPC_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tampered_html = tmp_dir / "deck.html"
            tampered_html.write_text(
                build_newcomer_deck.DECK_HTML.read_text(encoding="utf-8") + "<!-- drift -->",
                encoding="utf-8",
            )
            self.assertFalse(
                build_newcomer_deck.check_deck(
                    html_path=tampered_html,
                    pptx_path=build_newcomer_deck.DECK_PPTX,
                )
            )

            tampered_pptx = tmp_dir / "deck.pptx"
            tampered_pptx.write_bytes(build_newcomer_deck.DECK_PPTX.read_bytes() + b"x")
            self.assertFalse(
                build_newcomer_deck.check_deck(
                    html_path=build_newcomer_deck.DECK_HTML,
                    pptx_path=tampered_pptx,
                )
            )

        # Positive control: upstream evidence metric drift fails check_deck() closed
        drifted_metrics = dict(build_newcomer_deck.load_verified_metrics())
        drifted_metrics["approved_adapters"] = 4
        with mock.patch.object(build_newcomer_deck, "load_verified_metrics", return_value=drifted_metrics):
            self.assertFalse(build_newcomer_deck.check_deck())

        # Positive control: changing PO-04 status column to planned drops accepted count despite "accepted allocations" text
        real_po_text = build_newcomer_deck.REVIEW_004_MD.read_text(encoding="utf-8")
        accepted_before, total_before = build_newcomer_deck._count_po_register_statuses(real_po_text)
        self.assertEqual((accepted_before, total_before), (20, 21))
        mutated_lines = []
        for line in real_po_text.splitlines():
            if line.startswith("| `PO-04` |"):
                parts = line.rsplit("|", 2)
                self.assertEqual(len(parts), 3)
                line = f"{parts[0]}| **planned** |{parts[2]}"
            mutated_lines.append(line)
        accepted_after, total_after = build_newcomer_deck._count_po_register_statuses("\n".join(mutated_lines))
        self.assertEqual((accepted_after, total_after), (19, 21))

        with self.assertRaisesRegex(ValueError, "Disconnected table row"):
            build_newcomer_deck._count_po_register_statuses(
                "## 2. Proof-obligation register\n"
                "| PO | A | B | C | D | E | F | Status |\n"
                "|---|---|---|---|---|---|---|---|\n"
                "| `PO-01` | a | b | c | d | e | f | accepted |\n\n"
                "| `PO-02` | a | b | c | d | e | f | accepted |\n"
            )
        indented = (
            "## 2. Proof-obligation register\n"
            "| PO | A | B | C | D | E | F | Status |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "   | `PO-01` | a | b | c | d | e | f | accepted |\n"
            "    | `PO-02` | a | b | c | d | e | f | accepted |\n"
            "\t| `PO-03` | a | b | c | d | e | f | accepted |\n"
        )
        self.assertEqual(build_newcomer_deck._count_po_register_statuses(indented), (1, 1))
        with self.assertRaisesRegex(ValueError, "Missing section heading"):
            build_newcomer_deck._count_po_register_statuses("| `PO-01` | a | b | c | d | e | f | accepted |\n")
        fenced = (
            "## 2. Proof-obligation register\n"
            "| PO | A | B | C | D | E | F | Status |\n"
            "|---|---|---|---|---|---|---|---|\n"
            "| `PO-01` | a | b | c | d | e | f | accepted |\n\n"
            "```\n| `PO-02` | a | b | c | d | e | f | accepted |\n```\n"
        )
        self.assertEqual(build_newcomer_deck._count_po_register_statuses(fenced), (1, 1))

    def test_pptx_byte_determinism_structure_and_speaker_notes(self) -> None:
        metrics = build_newcomer_deck.load_verified_metrics()
        slides = build_newcomer_deck.build_slides(metrics)
        self.assertEqual(len(slides), 12)

        b1 = build_newcomer_deck.render_pptx_deck(slides, metrics)
        b2 = build_newcomer_deck.render_pptx_deck(slides, metrics)
        self.assertEqual(hashlib.sha256(b1).hexdigest(), hashlib.sha256(b2).hexdigest())

        prs = Presentation(io.BytesIO(build_newcomer_deck.DECK_PPTX.read_bytes()))
        self.assertEqual(len(prs.slides), 12)
        for idx, slide in enumerate(prs.slides, start=1):
            all_text = " ".join(
                sh.text_frame.text.strip()
                for sh in slide.shapes
                if sh.has_text_frame and sh.text_frame.text.strip()
            )
            self.assertIn(slides[idx - 1].title, all_text, f"Missing title on PPTX slide {idx}")
            notes = slide.notes_slide.notes_text_frame.text.strip()
            self.assertGreaterEqual(len(notes), 120, f"Short speaker notes on PPTX slide {idx}")

    def test_status_slide_distinguishes_archived_approval_from_changed_inputs(self) -> None:
        slide = Presentation(build_newcomer_deck.DECK_PPTX).slides[11]
        words = " ".join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)
        page = build_newcomer_deck.DECK_HTML.read_text(encoding="utf-8")
        note = build_program_build_log.r6_record()
        html_notes = page.split('aria-label="Speaker notes for slide 12">', 1)[1].split("</aside>", 1)[0]
        self.assertIn(note, html_notes)
        self.assertIn(note, page.split('aria-label="Speaker notes for slide 12">', 1)[0])
        for text in (words, slide.notes_slide.notes_text_frame.text, page):
            self.assertIn(note, text)
            self.assertNotIn("lifts R6", text)
            self.assertNotIn("closes R6", text)
            self.assertIn("historical register", text)
            self.assertIn("Changed inputs await review", text)
            self.assertNotIn("POs accepted", text)
            self.assertNotIn("Green Today", text)

    def test_archived_ece_replay_is_opt_in_on_both_status_slides_and_in_their_notes(self) -> None:
        html = build_newcomer_deck.DECK_HTML.read_text(encoding="utf-8")
        heading = html.split('data-slide="12" aria-label="Slide 12:', 1)[1]
        visible, notes = heading.split('aria-label="Speaker notes for slide 12">', 1)
        slide = Presentation(build_newcomer_deck.DECK_PPTX).slides[11]
        views = {
            "HTML slide": visible,
            "HTML notes": notes.split("</aside>", 1)[0],
            "PowerPoint slide": " ".join(shape.text for shape in slide.shapes if shape.has_text_frame),
            "PowerPoint notes": slide.notes_slide.notes_text_frame.text,
        }
        for name, text in views.items():
            with self.subTest(view=name):
                self.assertIn("The archived ECE replay on 2026-12-02 covered 384 R2 files across 27 cutoffs.", text)
                self.assertIn("scripts/check.sh skips this network replay by default.", text)
                self.assertNotIn("live ECE replay", text)
                self.assertNotIn("live upstream ECE replay", text)

        # One failed control cannot lower the displayed total alongside the pass count.
        metrics = build_newcomer_deck.load_verified_metrics()
        self.assertEqual(metrics["ece_replay_controls"], 4)
        changed = build_newcomer_deck.build_slides({**metrics, "ece_replay_negatives": 3})[11]
        self.assertIn("3 of 4 negative controls", changed.speaker_notes)

    def test_verification_slide_and_both_note_formats_match_the_registered_controls(self) -> None:
        count = 29
        page = build_newcomer_deck.DECK_HTML.read_text(encoding="utf-8")
        notes = page.split('aria-label="Speaker notes for slide 11">', 1)[1].split("</aside>", 1)[0]
        slide = Presentation(build_newcomer_deck.DECK_PPTX).slides[10]
        words = " ".join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)
        for text in (notes, slide.notes_slide.notes_text_frame.text):
            with self.subTest(surface=text[:50]):
                self.assertIn(f"all {count} registered faults", text)
                self.assertIn("optional dReal test", text)
                self.assertIn("PO-18 nonlinear", text)
                self.assertIn("inside scripts/check.sh", text)
                self.assertNotIn("dReal job", text)
        self.assertIn("optional local dReal4", page)
        for text in (page, words):
            self.assertIn(f"Each of {count} deliberate defects", text)
            self.assertIn(f"{build_newcomer_deck.load_verified_metrics()['quint_specs']} specs + {count} failing mutants", text)
        self.assertEqual(build_newcomer_deck.load_verified_metrics()["quint_controls"], count)

    def test_html_self_contained_12_slides_and_clear_writing_guard(self) -> None:
        html_text = build_newcomer_deck.DECK_HTML.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'<section class="slide', html_text)), 12)
        self.assertEqual(len(re.findall(r"<svg\b", html_text)), 12)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)
        self.assertNotIn("/Users/", html_text)
        self.assertNotIn("/Users/", (PPC_ROOT / "scripts/build_newcomer_deck.py").read_text(encoding="utf-8"))

        metrics = build_newcomer_deck.load_verified_metrics()
        slides = build_newcomer_deck.build_slides(metrics)
        for s in slides:
            prose = "\n".join([s.title, s.subtitle, s.speaker_notes, *s.bullets])
            self.assertNotIn(" - ", prose, f"Spaced hyphen in prose on slide {s.number}")
            texts = [s.title, s.subtitle, s.speaker_notes, *s.bullets]
            for val, desc in s.cards:
                texts.extend([val, desc])
            combined = "\n".join(texts)
            self.assertNotIn("\u2014", combined, f"Em dash on slide {s.number}")
            self.assertNotIn("\u2013", combined, f"En dash on slide {s.number}")
            for curly in ("\u2018", "\u2019", "\u201c", "\u201d"):
                self.assertNotIn(curly, combined, f"Curly quote on slide {s.number}")
            low = combined.lower()
            for word in BANNED_AI_WORDS:
                self.assertNotRegex(
                    low,
                    rf"\b{re.escape(word)}\b",
                    f"AI-tell word {word!r} found on slide {s.number}",
                )


if __name__ == "__main__":
    unittest.main()
