import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
THIN = SKILL.parent / "skills" / "session-supervisor" / "SKILL.md"

# The Read tool refuses a result over 25,000 tokens. SKILL.md is mostly
# English Markdown, measured at about 2.7 characters per token (lines 1-320,
# 70,989 characters, were 25,955 tokens), so 40,000 characters stay near
# 15,000 tokens with a margin for denser text.
MAX_PART_CHARS = 40_000
# The whole SKILL.md is read with one Read: 60,000 characters stay near 22,000
# tokens. Move situational procedures to references/ rather than raising this.
MAX_SKILL_CHARS = 60_000


class SkillMdPartsTest(unittest.TestCase):
    def test_whole_skill_md_fits_one_read(self):
        chars = len((SKILL / "SKILL.md").read_text(encoding="utf-8"))
        self.assertLessEqual(chars, MAX_SKILL_CHARS, f"SKILL.md has {chars} characters")

    def test_core_rules_stay_a_short_system_prompt(self):
        text = (SKILL / "references" / "core-rules.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Session supervisor: core rules\n"), "SKILL.md section 1 tells sv to look for this title")
        self.assertLessEqual(len(text), 10_000)

    def test_every_reference_skill_md_names_exists(self):
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        for name in sorted(set(re.findall(r"\(references/([\w.-]+\.md)\)", text))):
            self.assertTrue((SKILL / "references" / name).is_file(), f"references/{name} is missing")

    def test_every_part_the_thin_skill_allows_fits_one_read(self):
        m = re.search(r"parts of at most (\d+) lines \(`limit: (\d+)`", THIN.read_text(encoding="utf-8"))
        self.assertIsNotNone(m, "the thin skill must state the part size in lines")
        self.assertEqual(m.group(1), m.group(2))
        part = int(m.group(1))
        lines = (SKILL / "SKILL.md").read_text(encoding="utf-8").splitlines(keepends=True)
        for start in range(max(1, len(lines) - part + 1)):
            chars = len("".join(lines[start : start + part]))
            self.assertLessEqual(
                chars, MAX_PART_CHARS, f"lines {start + 1}-{start + part} of SKILL.md have {chars} characters"
            )


if __name__ == "__main__":
    unittest.main()
