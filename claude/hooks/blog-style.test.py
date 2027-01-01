import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("blog_style", Path(__file__).with_name("blog-style.py"))
blog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(blog)


class BlogStyleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"

    def post(self, name, body, series="Security", locale="en", metadata=""):
        directory = self.root if locale == "en" else self.root / locale
        directory.mkdir(exist_ok=True)
        path = directory / (name + ".md")
        path.write_text(f'---\nlocale: {locale}\nseries: "{series}"\n{metadata}---\n\n{body}\n')
        return path

    def compare(self, target=None, **options):
        return blog.compare(target, root=self.root, cache=self.cache, **options)

    def test_repeated_shapes_in_different_subjects_count_once_per_peer(self):
        def post(n, topic):
            return (f"[Post {n}](/blog/previous/) ended with {topic}.\n\n## Run it\n\n"
                    f"We tested the {topic} with one cold start.\n\n## Common pitfalls\n\n"
                    "The next post explains the results.\n")
        target = self.post("a", post(5, "timeouts"))
        self.post("b", post(3, "permissions") * 2)
        self.post("c", post(4, "profiles"), series="Other")
        report = self.compare(target)
        self.assertEqual((report["peers"], report["seriesPeers"]), (2, 1))
        by_kind = {item["kind"]: item for item in report["matches"]}
        self.assertEqual(by_kind["opening"]["pattern"], "post # ended")
        self.assertEqual(by_kind["opening"]["line"], 6)
        self.assertEqual(by_kind["ending"]["posts"], 2)
        self.assertEqual(by_kind["section order"]["pattern"], "run it → common pitfalls")
        self.assertEqual(by_kind["section order"]["seriesPosts"], 1)
        self.assertEqual(by_kind["section order"]["examples"][0][0], "b.md")
        self.assertIn("phrase", by_kind)
        self.assertIn("transition", by_kind)
        self.assertEqual(by_kind["transition"]["pattern"], "we tested the")

    def test_exclude_protected_text(self):
        raw = """---
title: Most developers just want to quit.
---
```js
## Common pitfalls
In this post we'll try something unusual.
```
~~~text
Most teams suggest this.
~~~
> The next post explains the results.
| The next post explains the results. |
<pre>In this article we'll do it.</pre>
<!-- ## Common pitfalls -->
`In this post we show the following.`
[Here](https://example.com/most/developers/)
"""
        p = blog.profile(raw, "en")
        self.assertFalse(p["habits"])
        self.assertFalse(p["grams"])
        self.assertFalse(any("common pitfalls" in s for s in p["signals"]))

    def test_habits(self):
        text = """In this post we check the code.

Most developers skip tests. No luck. No logs. No clues.

But wait. Why bother? This matters because the request can time out.

This matters because of latency.

- **One**
- **Two**
- **Three**

Then repeat.

1. **One**
2. **Two**
3. **Three**

> ⚠️ Stop here.
> ⚠️ Check this.
> ⚠️ Danger.

## Conclusion

The next post explains more."""
        cues = blog.profile(text, "en")["habits"]
        self.assertEqual(cues["opening announces the article"], [1])
        self.assertEqual(cues["three consecutive short sentences"], [3])
        self.assertEqual(cues["check evidence for generalisation"], [3])
        self.assertEqual(cues["check rhetorical questions"], [5])
        self.assertEqual(cues["staged suspense"], [5])
        self.assertEqual(cues["repeated explanation of stakes"], [5, 7])
        self.assertEqual(len(cues["three-item lists"]), 2)
        self.assertEqual(len(cues["repeated warning callouts"]), 3)
        self.assertEqual(len(cues["frequent bold leads or emphasis"]), 6)
        self.assertIn("recap or next-post preview", cues)
        self.assertIn("check whether the ending adds a decision", cues)

    def test_echoes_across_paragraphs_and_shifts_in_subject(self):
        body = ("No logs.\n\nNo trace.\n\nNo clue.\n\n## Recovery\n\n"
                "**Don't log tokens.** They can appear in the report.\n\n"
                "**Don't log addresses.** An address could identify the account.\n\n"
                "**Don't log cookies.** Redact their contents first.")
        item = blog.profile(body, "en")
        self.assertEqual(item["habits"]["three consecutive short sentences"], [1])
        self.assertEqual(item["signals"]["bold sequence|don't"], 9)
        self.assertEqual(item["habits"]["consecutive bold leads with the same opening"], [9])
        self.assertFalse(blog.profile('She said “Most developers do this.”', 'en')["habits"])
        self.assertFalse(blog.profile("One.\n\nTwo.\n\n## New task\n\nThree.", "en")["habits"])

    def test_triplets_and_repetition_need_more_than_one_occurrence(self):
        text = "I checked phones, tablets and laptops.\n\n- One\n- Two\n- Three\n"
        self.assertFalse(blog.profile(text, "en")["habits"])
        cues = blog.profile((text + "\n") * 2, "en")["habits"]
        self.assertEqual(cues["repeated prose triples"], [1, 7])
        self.assertEqual(cues["three-item lists"], [3, 9])

    def test_publication_filter_and_series_preflight(self):
        body = "## Exercise\n\nA worked example."
        self.post("p1", body)
        self.post("p2", body)
        self.post("other", body, "Other")
        self.post("held", body, metadata="draft: true\n")
        self.post("later", body, metadata="publishDate: 2998-01-01\n")
        future = self.post("future", body, metadata="publishDate: 2999-01-01\n")
        self.assertEqual(self.compare(future)["peers"], 4)
        plan = self.compare(series="Security")
        self.assertEqual(plan["peers"], 2)
        self.assertTrue(all(m["line"] is None for m in plan["matches"]))
        self.assertEqual(self.compare(series="New")["peers"], 0)

    def test_locales_use_english_metadata_and_separate_language_peers(self):
        for name in ("a", "b", "c"):
            self.post(name, "## English", metadata="draft: true\n" if name == "c" else "")
            self.post(name, "## El resultat\n\nMost developers fail.", locale="ca", series=name)
        target = self.root / "ca/a.md"
        report = blog.compare(target, cache=self.cache)
        self.assertEqual(report["peers"], 1)
        self.assertEqual(report["seriesPeers"], 1)
        self.assertEqual(report["matches"][0]["pattern"], "most developers fail")
        self.assertFalse(report["habits"])
        self.assertNotIn("english", json.dumps(report).lower())

    def test_cache_by_contents_and_exclusion_of_target(self):
        target = self.post("a", "## Example\n\nA different text.")
        peer = self.post("b", "## Example\n\nOne very private technical paragraph about the company.")
        baseline = self.compare(target)
        cached, = self.cache.glob("*.json")
        self.assertNotIn("private technical paragraph about", cached.read_text())
        self.assertEqual(cached.stat().st_mode & 0o077, 0)
        with patch.object(blog, "profile", wraps=blog.profile) as p:
            self.assertEqual(self.compare(target), baseline)
            self.assertEqual(p.call_count, 1)
            peer.write_text(peer.read_text().replace("Example", "Another"))
            self.assertFalse(self.compare(target)["matches"])
            self.assertEqual(p.call_count, 3)

    def test_missing_and_corrupt_cache(self):
        target = self.post("a", "The claim needs a source.")
        self.post("b", "The claim needs a source.")
        result = self.compare(target)
        cached, = self.cache.glob("*.json")
        cached.write_text("{bad")
        self.assertEqual(result, self.compare(target))
        self.assertEqual(result, blog.compare(target, cache=cached))

    def test_bounded_report_and_no_writes_to_articles(self):
        body = "\n\n".join("## Topic " + str(i) + "\n\nMost developers want to know what happens next." for i in range(150))
        target = self.post("a", body, metadata="status: locked\n")
        self.post("b", body)
        before = {p.name: p.read_bytes() for p in self.root.glob("*.md")}
        brief = blog.compact(self.compare(target))
        self.assertLessEqual(len(json.dumps(brief)), blog.LIMIT)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.glob("*.md")})
        self.assertEqual(brief["peers"], 1)
        self.assertEqual(brief["habits"][0][1], 150)


if __name__ == "__main__":
    unittest.main()
