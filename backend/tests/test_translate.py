"""翻訳の組み立て（translate）と、翻訳の版の区切りの行（pages）のテスト。LLM は呼ばない。"""

import unittest

import pages
import translate

SOURCE = "1枚目（全2枚）\n\n題\n\n本文A\n\n\n2枚目（全2枚）\n\n本文B\n"


class SplitTest(unittest.TestCase):
    def test_position_lines_are_made_in_the_target_language(self):
        for lang, first, second in (
            ("en", "Slide 1 of 2", "Slide 2 of 2"),
            ("zh-Hans", "第1张幻灯片（共2张）", "第2张幻灯片（共2张）"),
            ("ja-easy", "1枚目（全部で2枚）", "2枚目（全部で2枚）"),
        ):
            parts = translate.split_source(SOURCE, translate.LANGUAGES[lang])
            self.assertEqual([p.label for p in parts], [first, second])
            self.assertEqual(parts[0].chunks, ["題\n\n本文A"])

    def test_pages_use_page_words(self):
        parts = translate.split_source("3ページ目（全10ページ）\n\n本文\n", translate.LANGUAGES["en"])
        self.assertEqual(parts[0].label, "Page 3 of 10")

    def test_text_without_positions_is_one_part(self):
        parts = translate.split_source("シート「売上」\n\n表の文\n", translate.LANGUAGES["en"])
        self.assertEqual([(p.label, p.chunks) for p in parts], [("", ["シート「売上」\n\n表の文"])])

    def test_empty_page_keeps_its_position_line(self):
        source = "1枚目（全2枚）\n\n\n\n2枚目（全2枚）\n\n本文B\n"
        parts = translate.split_source(source, translate.LANGUAGES["en"])
        self.assertEqual([(p.label, p.chunks) for p in parts], [("Slide 1 of 2", []), ("Slide 2 of 2", ["本文B"])])
        text = translate.to_text(parts, [[], ["Body B"]])
        self.assertEqual(text, "Slide 1 of 2\n\n\nSlide 2 of 2\n\nBody B\n")

    def test_long_pages_are_split_at_blank_lines(self):
        body = "\n\n".join(["あ" * 40] * 10)
        chunks = translate.split_chunks(body, limit=100)
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertEqual("\n\n".join(chunks), body)

    def test_position_like_lines_from_the_llm_are_removed(self):
        self.assertEqual(translate.clean("Slide 9 of 9\n\nBody"), "Body")

    def test_estimate_counts_requests_per_page(self):
        est = translate.estimate(SOURCE, "en")
        self.assertEqual(est["requests"], 2)
        self.assertLess(est["jpy_low"], est["jpy_high"])


class TranslatedPagesTest(unittest.TestCase):
    TEXT = "Slide 1 of 2\n\nBody A\n\n\nSlide 2 of 2\n\nBody B\n"

    def test_page_body_and_replace_work_on_translated_positions(self):
        self.assertEqual(pages.page_body(self.TEXT, 2), "Body B")
        replaced = pages.replace_page(self.TEXT, 1, "New A")
        self.assertEqual(replaced, "Slide 1 of 2\n\nNew A\n\n\nSlide 2 of 2\n\nBody B\n")

    def test_position_lines_cannot_be_written_inside_a_page(self):
        for line in ("Page 3 of 4", "第3页（共4页）", "3ページ目（全部で4ページ）", "3ページ目（全4ページ）"):
            with self.assertRaises(pages.BadPageText):
                pages.replace_page(self.TEXT, 1, f"x\n{line}\ny")


if __name__ == "__main__":
    unittest.main()


class LanguageTest(unittest.TestCase):
    def test_relabel_and_split_english_source(self):
        en = translate.relabel(SOURCE, "en")
        self.assertTrue(en.startswith("Slide 1 of 2\n\n題"))
        parts = translate.split_source(en, translate.LANGUAGES["ja"])
        self.assertEqual([p.label for p in parts], ["1枚目（全2枚）", "2枚目（全2枚）"])

    def test_guess_by_characters(self):
        import language

        self.assertEqual(language.guess("1ページ目（全1ページ）\n\nこれは日本語の文書です。" * 3), "ja")
        self.assertEqual(language.guess("Page 1 of 1\n\nThis is an English document about accessibility."), "en")
        self.assertEqual(language.guess("这是一个关于无障碍的中文文件。我们需要更多的汉字来判断。"), "zh-Hans")
        self.assertEqual(language.guess("短い"), "ja")
