import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace


spec = importlib.util.spec_from_file_location('finish', Path(__file__).with_name('finish-doc.py'))
finish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(finish)


class FinishTests(unittest.TestCase):
    synthesis = dict(question="How many files?", answer="The verified number.",
                     organisation="Lead with the count.", consolidation="State the count once.")

    def test_comparison_retains_merged_findings_and_never_recycles_closed_ids(self):
        old = dict(findings=["timing", "date", "number"], issueIds=[[1], [4], [6]], lastIssue=8)
        defect = dict(location="L5", evidence="Sunday", consequence="wrong date", correction="Monday")
        same = dict(status="open", evidence="still wrong", finding=1)
        prior = dict(P1=same, P2=same, P3=dict(status="refuted", evidence="see L6", finding=0))
        result, record = finish.comparison_result(dict(findings=[defect, defect], prior=prior), old)
        self.assertEqual(record["issueIds"], [[1, 4], [9]])
        self.assertTrue(result[0].startswith("[D1,D4] "))
        self.assertTrue(result[1].startswith("[D9] "))

    def test_whole_review_requires_evidence_to_clear_a_prior_issue(self):
        def answer(data):
            message = dict(type="agent_message", text=json.dumps(data))
            events = [dict(type="item.completed", item=message), dict(type="turn.completed")]
            return SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, events)))

        article = "They finished the work."
        old = "1" * 64
        new = "2" * 64
        missing = dict(location="L1", evidence="promised", consequence="lost outcome", correction="finished")
        rejected = dict(verdict="NOT READY", findings=[missing], prior={})
        with patch.object(finish.subprocess, "run", return_value=answer(rejected)) as call:
            review = finish.independent_review(self.root, old, "They promised to finish.", "",
                                               original_text=article, track_review=True)
            self.assertIn("changing completion to intent", call.call_args.kwargs["input"])
            for check in ("Match each example", "complete quoted questions", "missing prepositions",
                          "trace each reference to a single value", "estimate from a stored result"):
                self.assertIn(check, call.call_args.kwargs["input"])
            self.assertTrue(review["findings"][0].startswith("[D1] "))
        with patch.object(finish.subprocess, "run", return_value=answer(dict(
                verdict="READY TO LOCK", findings=[], prior=dict(P1=dict(
                    status="resolved", evidence="repaired", finding=0))))) as retry, self.assertRaises(ValueError):
            finish.independent_review(self.root, old, "They promised to finish.", "",
                                      original_text=article, track_review=True)
        self.assertIn('"unchangedCandidate": true', retry.call_args.kwargs["input"])
        self.assertIn("[D1] L1 promised", retry.call_args.kwargs["input"])
        self.assertEqual(json.loads(Path(review["record"]).read_text())["verdict"], "NOT READY")
        clean = dict(verdict="READY TO LOCK", findings=[], prior={})
        options = dict(original_text=article, prior_review=old, track_review=True)
        with patch.object(finish.subprocess, "run", return_value=answer(clean)), self.assertRaises(ValueError):
            finish.independent_review(self.root, new, article, "", **options)
        self.assertFalse((self.root / (new + ".review.json")).exists())
        clean["prior"]["P1"] = dict(status="resolved", evidence="L1 finished", finding=0)
        with patch.object(finish.subprocess, "run", return_value=answer(clean)):
            review = finish.independent_review(self.root, new, article, "", **options)
            self.assertEqual(json.loads(Path(review["record"]).read_text())["rulings"], clean["prior"])

    def test_comparison_rejects_missing_or_inconsistent_rulings(self):
        old = dict(findings=["timing"])
        cleared = dict(status="resolved", evidence="L2 Monday", finding=0)
        for invalid in [None, {}, dict(P1=dict(cleared, evidence=" ")), dict(P1=dict(cleared, status="open")),
                        dict(P1=dict(cleared, finding=1)), dict(P1=dict(cleared, finding=False)),
                        dict(P1=cleared, P2=cleared)]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                finish.comparison_result(dict(findings=[], prior=invalid), old)
        for malformed in [dict(issueIds=[[]]), dict(issueIds=[[0]]), dict(issueIds=[[1, 1]])]:
            with self.assertRaises(ValueError):
                finish.comparison_result(dict(findings=[], prior=dict(P1=cleared)), dict(old, **malformed))
        with self.assertRaises(ValueError):
            finish.comparison_result(dict(findings=[dict(location="L8")], prior={}), {})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.doc = self.root / "a'b.md"
        self.doc.write_text('The release needs 42 files and five separate tests.\n')
        self.args = SimpleNamespace(action='prepare', target=self.doc, related=[], english=None,
                                    expected=None, blog=False, audit=None, review=False)

    def call(self, exit_code=0):
        with patch.object(Path, 'home', return_value=self.root), redirect_stdout(StringIO()) as out:
            self.assertEqual(finish.run(self.args), exit_code)
        return json.loads(out.getvalue())

    def prepare(self):
        result = self.call()
        self.args.action = 'check'
        self.args.original = result['original']
        self.args.base_sha = result['baseSha']
        return result

    def test_source_pins_only_prove_identical_bytes_in_available_local_revisions(self):
        src = self.root / "rule.ts"
        src.write_bytes(b"rule")
        records = finish.implementation_files([str(src)])
        head = b"a"*40
        for expected, answers in [({"S1":head.decode()}, [head, b"4", b"rule"]),
                                  ({}, [head, b"4", b"edit"]), ({}, [head, b"5"]), ({}, [OSError()])]:
            with patch.object(finish.subprocess, "check_output", side_effect=answers) as git:
                self.assertEqual(finish.matching_revisions(records), expected)
                self.assertEqual(git.call_args.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
                if expected:
                    self.assertEqual(git.call_args.args[0][-1], head.decode()+":./rule.ts")

    def test_first_person_design_story_and_local_revision_reach_the_snapshot(self):
        self.args.snapshot = self.args.blog = True
        self.doc.write_text('---\ntitle: "How I built a checklist"\n---\n\nI built one.\n')
        self.args.context = json.dumps(dict(implementation=[str(self.doc)]))
        with patch.object(finish, "matching_revisions", return_value={"S1":"a"*40}):
            result = self.prepare()
        self.assertTrue(result["personalTitle"])
        summary = Path(result["original"]).parent / (result["baseSha"]+".summary.json")
        self.assertEqual(json.loads(summary.read_text())["matchingRevisions"], {"S1":"a"*40})

    def test_implementation_citations_required_and_pinned_until_approval(self):
        src = self.root / "rule.ts"
        src.write_text("\nexport const limit = 5\n")
        self.args.context = json.dumps(dict(implementation=[str(src)]))
        base = self.prepare()
        folder = Path(base["original"]).parent
        self.assertFalse((folder / "context.json").exists())
        self.args.action, self.args.expected, self.args.plan = "revise", base["sha"], "edit"
        self.args.public = False
        (folder / "edit.json").write_text(json.dumps(dict(synthesis=self.synthesis,
            edits=[[1,1,"Require 42 files and five tests."]])))
        for bad in [None, "1", "3", "2,2", "0", "2;echo"]:
            self.args.source_lines = bad
            with self.assertRaisesRegex(ValueError, "implementation|source line"):
                self.call()
            self.assertEqual(finish.sha(self.doc), base["sha"])
        self.args.source_lines = "2"
        result = self.call()
        self.args.action, self.args.expected, self.args.source_lines = "check", result["sha"], None
        self.assertFalse(self.call()["failures"])
        src.write_text("\nexport const limit = 6\n")
        with self.assertRaisesRegex(ValueError, "implementation changed"):
            self.call()

    def test_cannot_mark_lines_checked_without_pinned_implementation(self):
        self.prepare()
        self.args.checked_lines = "1"
        with self.assertRaisesRegex(ValueError, "pinned implementation"):
            self.call()

    def test_external_context_is_only_verified_line_markers(self):
        candidate = "heroAlt: Three boxes.\nThe tiers were split later."
        with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["conflict"])) as cmd:
            for markers in ["I2","I0","R3","R2,image","R2;echo","I1,","R1,private.md:2"]:
                with self.assertRaises(ValueError):
                    finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_context=markers)
            cmd.assert_not_called()
            finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_context="I1,R2")
            raw = cmd.call_args.kwargs["input"]
            data = json.loads(raw.split("Data follows as JSON.\n")[-1])
            self.assertEqual(data, dict(candidate=candidate, original="old", lockedEnglish="", imageLines=[1], referenceLines=[2]))
            self.assertIn("unless imageLines records that check", raw)

    def test_sourced_declines_check_both_ends_of_original_ranges(self):
        def check(citation):
            finish.check_responses(dict(edits=[], responses=[citation]), 1, "Draft", "Draft", "Start\n\nEnd", set())
        for citation in ["L1-3 original evidence", "L1–L3: original evidence", "L3: original evidence"]:
            check(citation)
        for citation in ["L1-4 missing", "L1-2 blank", "L2-3 blank", "L3-1 reverse", "L1-3", "L1-0 invalid"]:
            with self.assertRaisesRegex(ValueError, "R1"):
                check(citation)

    def test_new_reader_retains_only_unchanged_sentence_evidence_on_the_same_source(self):
        text = "Draft.\nSenior roles only. Scores above 100 use the top band."
        files = [dict(path="/private/check.ts", sha="a"*64)]
        first = dict(implementationSentences=[[2, 1], [2, 2]], imageLines=[1])
        receipt = finish.preserve_checks(text, first, {}, files)
        self.assertNotIn("private", json.dumps(receipt))
        unchanged = dict(implementationSentences=[[2, 1]])
        finish.preserve_checks(text.replace("Draft", "Published"), unchanged, receipt, files)
        self.assertEqual(unchanged, dict(implementationSentences=[[2, 1], [2, 2]]))
        for changed, sources in [(text+" Extra claim.", files), ("Moved.\n"+text, files),
                                 (text, []), (text, [dict(files[0], sha="b"*64)])]:
            material = {}
            self.assertEqual(finish.preserve_checks(changed, material, receipt, sources), {})
            self.assertEqual(material, {})

    def test_evidence_after_emphasis_and_quoted_questions_has_stable_numbers(self):
        candidate = '**What we checked.** He asked *"Does it work?"* The answer was yes.'
        with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["conflict"])) as cmd:
            with self.assertRaisesRegex(ValueError, "missing evidence sentence"):
                finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_lines="1.4")
            cmd.assert_not_called()
            finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_lines="1.3")
            data = json.loads(cmd.call_args.kwargs["input"].split("Data follows as JSON.\n")[-1])
            self.assertEqual(data["implementationSentences"], [[1,3]])

    def test_tracked_review_discards_all_markers_on_a_miscounted_line(self):
        text = 'One. "Two." Three.\nKeep this. Next.'
        self.assertEqual(finish.sentence_starts(text), {1: ['One.', '"Two.', 'Three.'], 2: ['Keep this.', 'Next.']})
        sources = [dict(path="/private/test.ts", sha="a"*64)]
        key = "a"*64
        message = dict(type="agent_message", text=json.dumps(dict(verdict="READY TO LOCK", findings=[], prior={})))
        result = SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, [
            dict(type="item.completed", item=message), dict(type="turn.completed")])))
        with patch.object(finish.subprocess, "run", return_value=result) as cmd:
            with self.assertRaisesRegex(ValueError, "invalid checked lines"):
                finish.independent_review(self.root, key, text, "", original_text="old",
                                          checked_lines="1.0", track_review=True)
            cmd.assert_not_called()
            finish.independent_review(self.root, key, text, "", original_text="old", implementation=sources,
                                      checked_lines="1.2,2.1,1.4", checked_context="R1.1,R2.2", track_review=True)
            data = json.loads(cmd.call_args.kwargs["input"].split("Data follows as JSON.\n")[-1])
            self.assertEqual(data, dict(candidate=text, original="old", lockedEnglish="",
                                        implementationSentences=[[2,1]], referenceSentences=[[2,2]]))
            record = json.loads((self.root/(key+".review.json")).read_text())
            self.assertEqual(record["unverifiedLines"], [1])
            self.assertEqual([x[:2] for x in record["sourceChecks"]["checks"]], [[2,1]])
            self.assertEqual(finish.preserve_checks(text, {}, record, sources, {2}), {})

    def test_checked_sentence_excludes_adjacent_inference_and_private_sources(self):
        candidate = "Scroll position survives navigation. Reviewers must run the app. A demo follows."
        with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["conflict"])) as cmd:
            for marker in ["1.0", "1.4", "1.1.1", "1.1;echo", "1.1,1.", "1.1,source"]:
                with self.assertRaises(ValueError):
                    finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_lines=marker)
            for marker in ["I1.1", "R1.4", "R1.2,private"]:
                with self.assertRaises(ValueError):
                    finish.independent_review(self.root, "a"*64, candidate, "", original_text="old", checked_context=marker)
            cmd.assert_not_called()
            finish.independent_review(self.root, "a"*64, candidate, "", original_text="old",
                                      checked_lines="1.1,1.1", checked_context="R1.3")
            raw = cmd.call_args.kwargs["input"]
            data = json.loads(raw.split("Data follows as JSON.\n")[-1])
            self.assertEqual(data, dict(candidate=candidate, original="old", lockedEnglish="",
                                        implementationSentences=[[1,1]], referenceSentences=[[1,3]]))
            self.assertIn("cannot prescribe the means of verification", raw)

    def test_private_implementation_passes_only_verified_line_numbers(self):
        with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["conflict"])) as cmd:
            review = finish.independent_review
            for source, lines in [(None,"1"),("old","2"),("old","3"),("old","1,0"),("old","1;echo")]:
                with self.assertRaises(ValueError):
                    review(self.root,"a"*64,"Explanation\n\n","",original_text=source,checked_lines=lines)
            cmd.assert_not_called()
            review(self.root,"a"*64,"Explanation\n\n","",original_text="old",checked_lines="1")
            data = json.loads(cmd.call_args.kwargs["input"].split("Data follows as JSON.\n")[-1])
            self.assertEqual(data,dict(candidate="Explanation\n\n",original="old",lockedEnglish="",implementationLines=[1]))

    def test_comparison_is_for_blogs_and_updates_after_the_last_pass(self):
        target = "---\nlocale: en\nseries: Security\n---\n\n"
        self.doc.write_text(target + "This post covers retries in detail.\n\n## Common pitfalls\n")
        peer = self.root / "peer.md"
        peer.write_text(target + "This post covers tokens in detail.\n\n## Common pitfalls\n")
        unchanged = peer.read_bytes()
        original = self.prepare()
        self.assertEqual(original["blogStyle"]["seriesPeers"], 1)
        self.assertIn("opening", [m[0] for m in original["blogStyle"]["matches"]])
        self.assertEqual(original["failures"], [])
        self.doc.write_text(target + "The upload took three attempts.\n\n## Common pitfalls\n")
        result = self.call()
        self.assertNotEqual(result["sha"], original["sha"])
        self.assertEqual(result["blogStyle"]["habits"], [])
        self.assertNotIn("opening", [m[0] for m in result["blogStyle"]["matches"]])
        details = json.loads(Path(result["details"]).read_text())
        self.assertEqual(details["blogStyle"]["matches"][0]["examples"], [["peer.md", 8]])
        self.assertEqual(peer.read_bytes(), unchanged)

    def test_regular_document_does_not_read_blog_neighbours(self):
        result = self.prepare()
        self.assertNotIn("blogStyle", result)
        self.assertNotIn("blogStyle", json.loads(Path(result["details"]).read_text()))
        self.assertNotIn("blogStyle", self.call())

    def test_blog_root_survives_the_snapshot(self):
        self.args.blog = True
        self.args.blog_root = self.root / "blog"
        self.args.blog_root.mkdir()
        (self.args.blog_root / "second.md").write_text("---\nlocale: en\n---\nA post.\n")
        self.assertEqual(self.prepare()["blogStyle"]["peers"], 1)
        self.args.blog_root = None
        self.assertEqual(self.call()["blogStyle"]["peers"], 1)

    def test_exact_backup_and_stale_candidate(self):
        result = self.prepare()
        self.assertEqual(Path(result['original']).read_bytes(), self.doc.read_bytes())
        self.assertEqual(self.call()['sha'], result['sha'])
        self.args.expected = result['sha']
        self.doc.write_text('Changed 42 files.')
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.call()

    def test_unrelated_snapshot(self):
        self.prepare()
        other = self.root / 'other.md'
        other.write_bytes(self.doc.read_bytes())
        self.args.target = other
        with self.assertRaisesRegex(ValueError, 'wrong snapshot'):
            self.call()

    def test_backup_tampering(self):
        result = self.prepare()
        Path(result['original']).write_text('unrelated')
        with self.assertRaisesRegex(ValueError, 'backup'):
            self.call()

    def test_protected_and_quoted(self):
        (self.root / 'other.md').write_text('“The release needs 42 files and five separate tests.”')
        self.assertEqual(self.prepare()['inbound'], 1)
        self.doc.write_text('The release needs five tests.')
        result = self.call(1)
        self.assertEqual(result['lost'], 1)
        self.assertEqual(result['missing'], 1)
        self.assertGreater(result['changes'], 0)

    def test_style_reports_original_and_candidate(self):
        self.doc.write_text('Moreover, our service plays a vital role in the community. ' * 12)
        before = self.prepare()
        self.assertEqual(before, self.call())
        self.assertEqual(before['style']['tier'], 'high')
        self.assertIn('style', [h['kind'] for h in before['lint']])
        self.doc.write_text('The library opens on Saturdays. ' * 12)
        after = self.call()
        self.assertLess(after['style']['after'], after['style']['before'])
        self.assertEqual(after['style']['before'], before['style']['after'])
        self.assertEqual(after['style']['watermark'], 'unverified')
        details = json.loads(Path(after['details']).read_text())
        self.assertEqual(details['style']['before']['tier'], 'high')
        self.assertNotIn('style', [h['kind'] for h in details['lint']])

    def test_public_candidate_needs_local_review_after_every_edit(self):
        import public_prose
        self.prepare()
        self.args.public = True
        self.assertIn("local prose review pending for 1 passages",self.call(1)["failures"])
        with patch.object(Path, 'home', return_value=self.root):
            public_prose.remember([self.doc.read_text().strip()])
        self.assertEqual(self.call()['failures'],[])
        self.doc.write_text('The release needs 42 files and five more tests.')
        self.assertIn("local prose review pending for 1 passages",self.call(1)["failures"])

    def test_growth(self):
        self.prepare()
        self.doc.write_text(self.doc.read_text()+' Additional words.')
        self.assertEqual(self.call(1)['failures'], ['growth exceeds 2%'])

    def test_scoped_repeats_and_links(self):
        self.doc.write_text('---\ntitle: the the\n---\n# Head head\n> Yes yes\n- Go go\n| One one |\nA a\n'
                            '~~~\nthe the\n~~~\n' + chr(96)+'the the'+chr(96)+'\n'
                            '[link](absent.md) [here](#head-head) [missing](#oops)\n')
        result = self.prepare()
        lint = result['lint']
        self.assertEqual([x['scope'] for x in lint if x['kind']=='repeated-word'],
                         ['heading','quote','list','table','prose'])
        self.assertEqual([x['text'] for x in lint if x['kind']=='check-link'], ['absent.md','#oops'])

    def test_link_promises_grouped_per_local_article_with_current_lines(self):
        text = ("---\nlocale: en\n---\nSee [a](/blog/tool/).\n"
                "Get the full set [here](/blog/tool/#details).\n"
                "[b](/blog/two?view=full) [external](https://other.example/blog/tool)\n"
                "[bad](/blog/../file)\n~~~\n[ignored](/blog/code/)\n~~~\n")
        self.assertEqual(list(finish.link_findings(self.doc, text, False)), [])
        self.args.blog = self.args.snapshot = True
        self.doc.write_text(text)
        summary = self.prepare()
        result = json.loads((Path(summary["original"]).parent/(summary['baseSha']+'.summary.json')).read_text())
        self.assertEqual([(h['line'],h['text']) for h in result['lint'] if h['kind']=='check-destination'],
                         [(4, '/blog/tool at L4, L5'), (6, '/blog/two at L6')])
        self.assertEqual(list(finish.link_findings(self.doc, '[post](/blog/tool/)', False, True))[0]['line'], 1)

    def test_large_lint_ledger(self):
        self.doc.write_text('Test test\n'*28)
        result = self.prepare()
        self.assertEqual(len(result['lint']), 20)
        all_hits = json.loads(Path(result['details']).read_text())['lint']
        self.assertEqual(len(all_hits), result['lintCount'])
        self.assertEqual(all_hits[-1]['id'], 'L28')

    def test_locked_or_no_english(self):
        for status, locale in [('locked','en'), ('candidate','es')]:
            self.doc.write_text(f'---\nstatus: "{status}"\nlocale: {locale}\n---\nText')
            with self.assertRaisesRegex(ValueError, 'locked'):
                self.call()

    def test_status_is_immutable(self):
        self.doc.write_text('---\nstatus: draft\n---\nText')
        self.prepare()
        self.doc.write_text('---\nstatus: candidate\n---\nText')
        self.assertIn('status changed', self.call(1)['failures'])

    def test_parity_and_changed_english(self):
        en = self.root / 'en.md'
        content = '---\nstatus: locked\nlocale: en\ntitle: a\ndescription: b\nheroAlt: c\n---\nText\n'
        en.write_text(content)
        self.doc.write_text(content.replace('locked','candidate').replace('locale: en','locale: ca'))
        self.args.english = str(en)
        self.prepare()
        self.assertTrue(self.call()['blog'])
        self.doc.write_text(self.doc.read_text()+'\n# Test\n')
        self.assertIn('translation parity',self.call(1)['failures'])
        en.write_text(content+'Edit')
        with self.assertRaisesRegex(ValueError, 'English changed'):
            self.call()

    def test_independent_record(self):
        result = self.prepare()
        path = self.root / 'review.json'
        self.args.audit = str(path)
        record = dict(sha=result['sha'], findings=[], reviewer='codex', verdict='READY TO LOCK')
        for change in [dict(sha='0'*64),dict(findings=['minor']),dict(verdict='NOT READY'),dict(reviewer='editor')]:
            path.write_text(json.dumps({**record, **change}))
            with self.assertRaisesRegex(ValueError, 'independent review'):
                self.call()
        path.write_text(json.dumps(record))
        self.assertEqual(self.call()['external']['sha'],result['sha'])
        with self.assertRaisesRegex(ValueError, 'independent review'):
            finish.audit_record(path, result['sha'], 'b'*64)


    def test_review_issues_fail_exit_and_preserve_findings(self):
        self.args.blog = True
        result = self.prepare()
        self.args.review = True
        self.args.expected = result['sha']
        with patch.object(finish.subprocess, 'run', return_value=self.reply('NOT READY', ['fix claim'])):
            self.assertEqual(self.call(1)['external']['findings'], ['fix claim'])

    def test_locked_crlf(self):
        self.doc.write_bytes(b'---\r\nstatus: locked\r\n---\r\nText')
        with self.assertRaisesRegex(ValueError, 'locked target'):
            self.call()

    def test_whole_comparison_during_repairs_cannot_freeze_the_draft(self):
        self.args.blog = True
        result = self.prepare()
        self.args.review = self.args.preliminary = True
        self.args.expected = result["sha"]
        with patch.object(finish.subprocess, "run", return_value=self.reply("READY TO LOCK", [])):
            external = self.call()["external"]
        self.args.review, self.args.audit = False, external["record"]
        self.call()
        manifest = Path(result["original"]).parent / "manifest.json"
        self.assertNotIn("approvedSha", json.loads(manifest.read_text()))
        self.args.preliminary = False
        self.call()
        self.assertEqual(json.loads(manifest.read_text())["approvedSha"], result["sha"])

    def test_external_reviewer_only_after_freeze_and_only_for_blog(self):
        result = self.prepare()
        self.args.review = True
        self.args.expected = result['sha']
        with patch.object(finish.subprocess, 'run') as command:
            with self.assertRaisesRegex(ValueError, 'frozen blog'):
                self.call()
            command.assert_not_called()

    def test_restricted_review_from_stdin_and_reuse(self):
        self.args.blog = True
        result = self.prepare()
        self.args.review = True
        self.args.expected = result['sha']
        def reviewer(cmd, **kwargs):
            self.assertEqual(cmd[cmd.index('--sandbox')+1], 'read-only')
            self.assertIn('--ignore-user-config',cmd)
            for flag in ['shell_tool','apps','plugins','browser_use','unified_exec','code_mode_host']:
                self.assertEqual(cmd[cmd.index(flag)-1], '--disable')
            self.assertEqual(cmd[-1],'-')
            self.assertNotIn(str(self.doc), ' '.join(cmd))
            self.assertIn('42 files',kwargs['input'])
            self.assertIn('identify the requested action',kwargs['input'])
            self.assertIn('Apply proposed edits mentally in context',kwargs['input'])
            self.assertIn('concise replacement in the same language',kwargs['input'])
            self.assertIn('untested case from a negative result',kwargs['input'])
            return self.reply('READY TO LOCK', [])
        with patch.object(finish.subprocess,'run',side_effect=reviewer):
            external = self.call()['external']
        self.assertEqual(external['sha'], result['sha'])
        self.args.audit = external['record']
        self.args.review = False
        self.assertEqual(self.call()['external']['verdict'],'READY TO LOCK')

    def reply(self, verdict, findings, kind='agent_message'):
        msg = json.dumps(dict(verdict=verdict,findings=findings))
        events = [dict(type='item.completed',item=dict(type=kind,text=msg)),dict(type='turn.completed')]
        return SimpleNamespace(returncode=0,stdout='\n'.join(map(json.dumps,events)))

    def test_only_disabled_host_startup_warning_is_expected(self):
        warning = dict(type='error',severity='warning',message=(
            'Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed; '
            'enable the host.'))
        def review(item, during=False):
            events = [dict(type='item.completed',item=item), dict(type='turn.started')]
            if during:
                events.reverse()
            reply = self.reply('NOT READY',['minor'])
            reply.stdout = '\n'.join([*map(json.dumps,events),reply.stdout])
            with patch.object(finish.subprocess,'run',return_value=reply):
                return finish.independent_review(self.root,'a'*64,'text','')
        self.assertEqual(review(warning)['findings'], ['minor'])
        for bad in [dict(warning,severity='error'),dict(warning,message='unexpected warning'),
                    dict(warning,type='command_execution')]:
            with self.assertRaises(ValueError):
                review(bad)
        with self.assertRaises(ValueError):
            review(warning, during=True)

    def test_incomplete_or_contradictory_external_verdict(self):
        for result in [self.reply('READY TO LOCK',['minor']),self.reply('NOT READY',[]),
                       self.reply('READY TO LOCK',[],'command_execution'),SimpleNamespace(returncode=0,stdout='')]:
            with patch.object(finish.subprocess,'run',return_value=result):
                with self.assertRaises(ValueError):
                    finish.independent_review(self.root,'a'*64,'text','')

    def test_prior_findings_need_the_same_authorised_original_and_a_fresh_verdict(self):
        old, new = 'a'*64, 'b'*64
        review = finish.independent_review
        with patch.object(finish.subprocess, 'run', return_value=self.reply('NOT READY', ['meaning changed'])):
            first = review(self.root, old, 'first draft', '', original_text='source')
        with patch.object(finish.subprocess, 'run', return_value=self.reply('READY TO LOCK', [])) as cmd:
            for digest, source, prior in [(old, 'source', old), (new, None, old), (new, 'other', old),
                                          (new, 'source', '../file'), (new, 'source', 'c'*64)]:
                with self.assertRaises(ValueError):
                    review(self.root, digest, 'revised', '', original_text=source, prior_review=prior)
            cmd.assert_not_called()
            current = review(self.root, new, 'revised', '', original_text='source', prior_review=old)
            data = json.loads(cmd.call_args.kwargs['input'].split('Data follows as JSON.\n')[-1])
            self.assertEqual(data, dict(candidate='revised', lockedEnglish='', original='source',
                                        previousFindings=['meaning changed']))
            self.assertEqual(finish.audit_record(current['record'],new)['sha'],new)
            with self.assertRaises(ValueError):
                finish.audit_record(first['record'],new)
            with self.assertRaises(ValueError):
                review(self.root, 'd'*64, 'next', '', original_text='source', prior_review=new)
            self.assertEqual(cmd.call_count,1)

    def test_link_evidence_is_scoped_to_the_same_link_and_authorised_source(self):
        old = 'Original\n[All](/blog/test/)\nText\n'
        new = '[Examples](/blog/test/#examples)\n[Other](/blog/other/)\n'
        with patch.object(finish.subprocess, 'run', return_value=self.reply('NOT READY', ['other defect'])) as cmd:
            for source, links in [(None, '2-1'),(old, '1-1;other'),(old, '0-1'),(old, ','.join(['2-1']*41))]:
                with self.assertRaises(ValueError):
                    finish.independent_review(self.root,'a'*64,new,'',original_text=source,checked_links=links)
            cmd.assert_not_called()
            result = finish.independent_review(self.root,'a'*64,new,'',original_text=old,checked_links='2-1,2-2,2-1,3-1')
            data = json.loads(cmd.call_args.kwargs['input'].split('Data follows as JSON.\n')[-1])
            self.assertEqual(data,dict(candidate=new,original=old,lockedEnglish='',checkedLinkCorrections=[[2,1]]))
            self.assertEqual(result['findings'],['other defect'])

    def test_independent_review_checks_protected_diagram_in_context(self):
        card = '<div class="dt-card">\n  <div>One point</div>\n</div>'
        with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["conflict"])) as cmd:
            result = finish.independent_review(self.root, "a"*64, card, "", original_text=card)
            prompt = cmd.call_args.kwargs["input"]
            self.assertIn("Reassess the exhibit and explanation", prompt)
            self.assertEqual(json.loads(prompt.split("Data follows as JSON.\n")[-1])["candidate"], card)
            self.assertEqual(result["findings"], ["conflict"])

    def test_independent_defects_are_actionable(self):
        with patch.object(finish.subprocess,'run',return_value=self.reply('NOT READY',['minor'])):
            result = finish.independent_review(self.root,'a'*64,'text','')
            self.assertEqual(result['findings'],['minor'])
            with self.assertRaises(ValueError):
                finish.audit_record(result['record'],'a'*64)


    def test_labelled_id_must_match_the_protected_kind(self):
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = False
        plan = Path(base['original']).parent / 'edit.json'
        data = dict(synthesis=self.synthesis, edits=[[1,1,'The release needs 41 files and five separate tests.']])
        for bad in ['code 1', 'number 0', 'number 2', '1', 'number 1 extra']:
            data['corrections'] = [[bad,'release manifest']]
            plan.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'invalid technical'):
                self.call()
            self.assertEqual(self.doc.read_bytes(), Path(base['original']).read_bytes())
        data['corrections'] = [['number 1','release manifest']]
        plan.write_text(json.dumps(data))
        self.assertEqual(self.call()['corrections'],{'1':'release manifest'})

    def test_retain_only_changed_lines_from_the_verified_local_draft(self):
        import public_prose
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = True
        folder = Path(base['original']).parent
        plan = folder / 'edit.json'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[])))
        rewrite = "It needs 42 files and five separate tests.\n"
        with patch.object(Path,'home',return_value=self.root):
            public_prose.remember([rewrite.strip()])
        with patch.object(public_prose, 'prepare',return_value=(rewrite,dict(checked=1))):
            edited = self.call()
        self.assertEqual(edited['localChanges'],[[1,rewrite.strip()]])
        self.args.expected = edited['sha']
        self.args.retain_local = '2'
        with self.assertRaisesRegex(ValueError,'only changed'):
            self.call()
        self.args.retain_local = '1'
        draft = folder / 'edit.draft'
        original = draft.read_bytes()
        draft.write_text('Unverified replacement')
        with self.assertRaisesRegex(ValueError,'stale local'):
            self.call()
        draft.write_bytes(original)
        restored = self.call()
        self.assertEqual(restored['sha'],base['sha'])
        self.assertEqual(restored['localChanges'],[])
        self.assertEqual(restored['failures'],[])
        self.assertEqual(self.doc.read_bytes(),original)

    def test_synthesis_precedes_all_edit_and_repair_plans(self):
        base = self.prepare()
        self.args.action = 'revise'
        self.args.expected = base['sha']
        self.args.public = False
        for step in ('edit','repair1','repair2','repair3','repair4','repair5','repair6','repair7','repair8','repair9','repair10'):
            self.args.plan = step
            plan = Path(base['original']).parent / (step + '.json')
            for invalid in [None, {}, *[dict(self.synthesis, **{k:' '}) for k in self.synthesis]]:
                plan.write_text(json.dumps(dict(synthesis=invalid, edits=[])))
                with self.assertRaisesRegex(ValueError, 'synthesise'):
                    self.call()
            self.assertEqual(self.doc.read_bytes(), Path(base['original']).read_bytes())

    def test_local_repair_rejects_extra_missing_and_overlapping_context(self):
        self.doc.write_text('The release needs 42 files.\nThe team runs tests.\nThe team ships.\n')
        base = self.prepare()
        self.args.action, self.args.plan = 'revise', 'repair2'
        self.args.expected, self.args.public = base['sha'], False
        plan = Path(base['original']).parent / 'repair2.json'
        edit = [2, 2, 'Tests run.']
        for scope, edits in [('2', [edit, [3,3,'Ship.']]), ('2,3', [edit]),
                             ('2', [[2,3,'Test and ship.']]), ('2,0', [edit]), ('', [edit])]:
            self.args.only_lines = scope
            plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=edits)))
            with self.assertRaisesRegex(ValueError, 'repair'):
                self.call()
            self.assertEqual(self.doc.read_bytes(), Path(base['original']).read_bytes())
        self.args.only_lines = '2'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[edit])))
        self.call()
        self.assertEqual(self.doc.read_text(), 'The release needs 42 files.\nTests run.\nThe team ships.\n')

    def test_patch_preserves_untouched_lines_and_rejects_overlaps(self):
        self.assertEqual(finish.patch_lines('a\nb\nc\n', [[3,3,''],[1,1,'AAA']]),'AAA\nb\n')
        for edits in ([[1,2,'a'],[2,2,'b']], [[0,1,'x']], [[3,3,'x']]):
            with self.assertRaises(ValueError):
                finish.patch_lines('a\nb\n', edits)

    def test_prose_counts_exclude_frontmatter_and_quoted_fences(self):
        self.assertEqual(finish.prose_words('---\ntitle: Foo\n---\nOne [link](https://a)\n> ```ts\n> let x\n> ```\n'), 2)
        self.doc.write_text('Opening words.\n\n```\n'+'ignored '*100+'\n```\n')
        self.prepare()
        self.doc.write_text(self.doc.read_text().replace('Opening','Extra opening'))
        self.assertIn('unexplained prose growth', self.call(1)['failures'])

    def test_revision_requires_specific_correction_and_freezes_examples(self):
        self.doc.write_text('Plan 42.\n\n```\nreturn 42\n```\n')
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = False
        plan = Path(base['original']).parent / 'edit.json'
        data = dict(synthesis=self.synthesis, edits=[[1,1,'Plan 41.'],[4,4,'return 41']])
        plan.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,'protected'):
            self.call()
        self.assertEqual(self.doc.read_bytes(),Path(base['original']).read_bytes())
        data['corrections'] = [[1,'source:1 return 41'], [2,'source:1 return 41']]
        plan.write_text(json.dumps(data))
        result = self.call()
        self.assertEqual(result['missing'],2)
        self.assertEqual(result['failures'],[])
        self.args.action='check'
        self.args.expected=None
        self.doc.write_text(self.doc.read_text().replace('return 41','return 43'))
        self.assertIn('technical examples or evidence changed',self.call(1)['failures'])

    def test_settled_edits_cannot_override_inventory(self):
        self.args.settled = True
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = False
        plan = Path(base['original']).parent / 'edit.json'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,'Changed.']],corrections=[[1,'reason']])))
        with self.assertRaisesRegex(ValueError,'settled'):
            self.call()


    def test_repair_returns_all_actionable_failures_before_local_review(self):
        import public_prose
        (self.root / "peer.md").write_text("“The release needs 42 files and five separate tests.”")
        self.args.blog = self.args.snapshot = True
        self.args.context = json.dumps(dict(proseTarget=7))
        base = self.prepare()
        self.args.snapshot = False
        self.args.public = True
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent
        plan = dict(synthesis=self.synthesis, sections=[dict(claims=[1], blocks=[
            "A release needs several files and five tests."])])
        (folder/"edit.json").write_text(json.dumps(plan))
        before = (folder/"manifest.json").read_bytes()
        with patch.object(public_prose, "prepare") as local:
            with self.assertRaises(ValueError) as raised:
                self.call()
            for message in ["restore protected values", "42", "budget 7", "Recover 1", "restore quoted content"]:
                self.assertIn(message,str(raised.exception))
            local.assert_not_called()
        self.assertEqual(self.doc.read_bytes(),Path(base["original"]).read_bytes())
        self.assertEqual(before,(folder/"manifest.json").read_bytes())
        self.assertFalse((folder/"edit.draft").exists())

    def test_wrong_repair_scope_does_not_hide_inventory_or_budget(self):
        submit = self.density_plan()
        first = submit("Require 42 files and five tests.")
        self.args.plan, self.args.expected = "repair1", first["sha"]
        self.args.only_lines = "1,2"
        with self.assertRaises(ValueError) as raised:
            submit("Require these additional files and five separate tests.")
        for message in ["Missing [2]", "restore protected values", "budget 7", "Recover 1"]:
            self.assertIn(message,str(raised.exception))
        self.assertEqual(finish.sha(self.doc),first["sha"])

    def test_expensive_review_waits_for_growth_and_inbound_checks(self):
        import public_prose
        (self.root / 'peer.md').write_text('“The release needs 42 files and five separate tests.”')
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = True
        plan = Path(base['original']).parent / 'edit.json'
        with patch.object(public_prose, 'prepare') as local:
            for replacement,reason in [('The release needs 42 files and five separate tests. More words.','over ceiling'),
                                       ('The release needs 42 files.','quoted content')]:
                plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,replacement]],growth='justified')))
                with self.assertRaisesRegex(ValueError,reason):
                    self.call()
            local.assert_not_called()
        self.assertEqual(self.doc.read_bytes(),Path(base['original']).read_bytes())



    def test_snapshot_saves_original_inventory_and_returns_only_bound_counts(self):
        self.args.snapshot = True
        self.args.blog = True
        result = self.prepare()
        self.assertEqual(set(result), {'proseBefore','before','original','baseSha','blog'})
        self.assertEqual(result['proseBefore'], 9)
        original = Path(result['original'])
        self.assertEqual(result['baseSha'], finish.sha(original))
        summary = json.loads((original.parent / (result['baseSha']+'.summary.json')).read_text())
        self.assertEqual(summary['protectedIds']['number']['1'], [1,'42'])
        self.assertIn('keepQuotes',summary)
        self.assertEqual(summary['lintCount'],len(summary['lint']))

    def test_blog_growth_cannot_hide_behind_code_or_a_growth_note(self):
        import public_prose
        self.args.blog = True
        self.doc.write_text('The release needs 42 files and five separate tests.\n\n```\n'+'ignored '*100+'\n```\n')
        base = self.prepare()
        self.args.action = 'revise'
        self.args.plan = 'edit'
        self.args.expected = base['sha']
        self.args.public = True
        plan = Path(base['original']).parent / 'edit.json'
        with patch.object(public_prose, 'prepare') as local:
            for n, line in enumerate(['The release needs 42 files and five separate tests.',
                                      'The release needs 42 files and five separate tests today.'],1):
                plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,line]], growth='essential')))
                with self.assertRaisesRegex(ValueError,'cut at least %d prose words' % n):
                    self.call()
            local.assert_not_called()
        self.assertEqual(self.doc.read_bytes(),Path(base['original']).read_bytes())
        shorter = 'The release needs 42 files and five tests.'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,shorter]])))
        with patch.object(public_prose, 'prepare',return_value=(self.doc.read_text(),dict(checked=1))):
            result = self.call()
            self.assertEqual(result['failures'],[])
            self.assertEqual(result['prose'],dict(before=9,after=8))
            self.assertEqual(result['localChanges'],[])
        self.assertEqual(self.doc.read_text().splitlines()[0],shorter)
        self.args.action='check'
        self.args.public=False
        self.args.expected=None
        self.doc.write_bytes(Path(base['original']).read_bytes())
        self.assertIn('English article prose did not shrink',self.call(1)['failures'])

    def test_new_absolute_claims_need_evidence_even_when_prose_shrinks(self):
        same = 'Always keep the original.\n'
        code = '\n```ts\nconst mode = "never";\n```\n'
        base = same + 'Deletes have no backoff loop. The interceptor can replay them.\n' + code
        draft = same + 'Deletes never retry.\n' + code
        self.doc.write_text(draft)
        hits, _ = finish.lint(self.doc, draft, base)
        self.assertEqual([(h['line'],h['text']) for h in hits if h['kind']=='check-scope'], [(2,'never')])

    def test_single_operation_claims_need_the_end_to_end_count(self):
        same = 'One option is enough.\n'
        base = same + 'The middleware can reissue a call.\n'
        draft = same + 'Delete is one request with no retry loop.\n\nThis runs only once.\n'
        self.doc.write_text(draft)
        hits, _ = finish.lint(self.doc, draft, base)
        self.assertEqual([(h['line'],h['text']) for h in hits if h['kind']=='check-scope'],
                         [(2,'one request'),(4,'only once')])

    def test_over_budget_feedback_shows_full_target_and_gap(self):
        self.args.blog = True
        self.doc.write_text(('example ' * 100).strip()+'\n')
        base = self.prepare()
        self.args.action = 'revise'
        self.args.expected = base['sha']
        self.args.public = False
        self.args.plan = 'edit'
        plan = Path(base['original']).parent / 'edit.json'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,'example '*115]])))
        with self.assertRaisesRegex(ValueError,'115 prose words. Aim for 80, about 35 fewer'):
            self.call()
        self.assertEqual(self.doc.read_bytes(),Path(base['original']).read_bytes())

    def test_synthesis_feedback_rebalances_counts_including_headings_but_excludes_examples(self):
        plan = dict(sections=[dict(blocks=["## When to retry", 1, "Try again."]),
                              dict(blocks=[2, "Use the same path.", [3,"old","new"]]),
                              dict(blocks=["Stop."])])
        self.assertIn("5/3, 4/2, 1/1", finish.section_feedback(plan,6))
        self.assertEqual(finish.section_feedback(plan,10),"")
        self.assertEqual(finish.section_feedback(dict(sections=[]),1),"")

    def test_section_rebalance_leaves_room_for_repairs(self):
        plan = dict(sections=[dict(blocks=["first " * 700]), dict(blocks=["last " * 700])])
        feedback = finish.section_feedback(plan, 1200)
        self.assertIn('target 1200. Aim for 1092 before repairs', feedback)
        self.assertIn('700/546, 700/546', feedback)
        self.assertEqual(finish.section_feedback(plan, 1400), '')

    def density_plan(self):
        self.args.blog = self.args.snapshot = True
        self.args.context = json.dumps(dict(proseTarget=7))
        base = self.prepare()
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent

        def submit(line, growth=""):
            body = (dict(sections=[dict(claims=[1], blocks=[line])]) if self.args.plan == "edit"
                    else dict(edits=[[1, 1, line]]))
            (folder / (self.args.plan + ".json")).write_text(json.dumps(
                dict(synthesis=self.synthesis, growth=growth, **body)))
            return self.call()
        return submit

    def test_requested_ceiling_blocks_draft_and_repair_even_with_growth(self):
        self.doc.write_text("The release needs a total of 42 files and five separate tests.\n")
        self.args.blog = self.args.snapshot = True
        self.args.context = json.dumps(dict(proseTarget=7, enforceTarget=True))
        base = self.prepare()
        self.assertTrue(base["enforceTarget"])
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent
        plan = dict(synthesis=self.synthesis, growth="Separate tests have to be distinct.",
                    sections=[dict(claims=[1], blocks=["The release needs 42 files and five tests."])])
        (folder/"edit.json").write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "budget 7.*Recover 1"):
            self.call()
        self.assertEqual(finish.sha(self.doc), base["baseSha"])
        plan["sections"][0]["blocks"] = ["Require 42 files and five tests."]
        (folder/"edit.json").write_text(json.dumps(plan))
        accepted = self.call()
        self.assertEqual(accepted["prose"]["after"], 6)
        self.args.plan, self.args.expected, self.args.issues = "repair1", accepted["sha"], 1
        repair = dict(synthesis=self.synthesis, responses=[1], growth="Distinct tests matter.",
                      edits=[[1,1,"Require precisely 42 files and five separate tests."]])
        (folder/"repair1.json").write_text(json.dumps(repair))
        with self.assertRaisesRegex(ValueError, "budget 7.*Recover 1"):
            self.call()
        self.assertEqual(finish.sha(self.doc), accepted["sha"])
        repair["edits"][0][-1] = "Require 42 files and five separate tests."
        (folder/"repair1.json").write_text(json.dumps(repair))
        result = self.call()
        self.assertEqual(result["prose"]["after"],7)
        self.assertEqual(result["growth"],"")

    def test_duration_caption_is_frozen_before_repairs(self):
        card = '<div class="dt-card">\n  <div class="dt-foot">A trial in a 3 to 5 day window.</div>\n</div>'
        original = "A very long introductory passage to this particular exhibit.\n\n"+card+"\n"
        self.doc.write_text(original)
        self.args.blog = self.args.snapshot = True
        self.args.context = json.dumps(dict(prepareCaptions=True))
        base = self.prepare()
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent
        self.assertEqual(Path(base['original']).read_text(),original)
        (folder/"edit.json").write_text(json.dumps(dict(synthesis=self.synthesis,
            sections=[dict(claims=[1],blocks=["A trial.",dict(diagram=1)])])))
        accepted = self.call()
        self.assertIn(card.replace("3 to 5 day","3-to-5-day"),self.doc.read_text())
        self.args.plan, self.args.expected = "repair1", accepted["sha"]
        (folder/"repair1.json").write_text(json.dumps(dict(synthesis=self.synthesis,
            edits=[[4,4,'  <div class="dt-foot">A trial in a 3-to-5-day period.</div>']])))
        with self.assertRaisesRegex(ValueError,"diagram"):
            self.call()
        self.assertEqual(finish.sha(self.doc),accepted["sha"])
        for untouched in (card.replace('dt-foot','dt-head'),card.replace('day window','days'),
                          card.replace('window','<b>window</b>'),'<div class="dt-foot">a 3 to 5 day test</div>'):
            self.assertEqual(finish.prepare_captions(untouched),untouched)

    def test_optional_cuts_stop_at_target_and_only_use_proposed_passages(self):
        self.density_plan()
        folder = Path(self.args.original).parent
        plan = folder / "edit.json"
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, sections=[
            dict(claims=[1], blocks=["The release needs exactly 42 files and five tests."])],
            spareCuts=[["42", ""], ["exactly ", ""], ["The release needs", "Require"], ["five", ""]])))
        first = self.call()
        self.assertEqual(self.doc.read_text().strip(), "Require 42 files and five tests.")
        self.assertEqual(json.loads(plan.read_text())["appliedCuts"], [2,3])
        self.args.plan, self.args.expected = "repair1", first["sha"]
        plan = folder / "repair1.json"
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,"Require precisely 42 files and five separate tests."]],
                                        spareCuts=[["missing", ""], ["precisely ", ""], ["separate ", ""]])))
        self.assertEqual(self.call()['prose']['after'],7)
        self.assertEqual(self.doc.read_text().strip(),"Require 42 files and five separate tests.")
        self.assertEqual(json.loads(plan.read_text())["appliedCuts"],[2])

    def test_spare_cuts_keep_platform_names_and_qualifications(self):
        for old, new in [("the native iOS and Android apps", "the native apps"),
                         ("Teams should not have to wait", "Teams should wait"),
                         ("We can retry after the timeout", "We retry"),
                         ("It is worth checking the cache", "Check the cache"),
                         ("I expect the kit to work", "The kit works"),
                         ("Teams sometimes test on Friday", "Teams test on Friday"),
                         ("The job ran on Friday", "")]:
            data = dict(edits=[[1,1,old]],spareCuts=[[old,new]])
            self.assertEqual(finish.optional_cuts(data,old,1,lambda plan:plan['edits'][0][2]),old)
            self.assertNotIn("appliedCuts",data)

    def test_optional_cuts_cannot_expand_scope_or_bypass_protections(self):
        data = dict(edits=[[2,2,"Try again and again with 42 files."]])
        before = "Keep this line.\nAnother line.\n"
        render = lambda plan: finish.patch_lines(before,plan["edits"],stable=True)
        draft = render(data)
        data["spareCuts"] = [["Keep this line.", "Keep."],["again", ""],["42 files","files"]]
        self.assertEqual(finish.optional_cuts(data,draft,5,render),draft)
        self.assertNotIn("appliedCuts",data)
        data["spareCuts"] = [["Try again", "Try"]]
        self.assertEqual(finish.optional_cuts(data,draft,100,render),draft)
        self.assertNotIn("appliedCuts",data)
        for cuts in [[["a","b"]]*13, [["a","b\nc"]], ["oops"]]:
            with self.assertRaises(ValueError):
                finish.optional_cuts(dict(data,spareCuts=cuts),draft,5,render)

    def test_density_rejects_over_target_and_repair_regrowth_before_writing(self):
        submit = self.density_plan()
        with self.assertRaisesRegex(ValueError, "budget 7.*Recover 1.*8/7"):
            submit("The release needs 42 files and five tests.")
        self.assertEqual(finish.sha(self.doc), self.args.expected)
        first = submit("Require 42 files and five tests.")
        self.args.plan, self.args.expected = "repair1", first["sha"]
        with self.assertRaisesRegex(ValueError, "budget 7.*Recover 1"):
            submit("Require precisely 42 files and five separate tests.", "  ")
        self.assertEqual(finish.sha(self.doc), first["sha"])
        note = "Without separate, readers could run one test five times."
        accepted = submit("Require 42 files and five separate tests.", note)
        self.assertEqual(accepted["growth"], note)
        self.assertEqual(accepted["prose"]["after"], 7)
        self.args.plan, self.args.expected = "repair2", accepted["sha"]
        self.assertEqual(submit("42 files and five separate tests.")["prose"]["after"], 6)
        self.doc.write_text("Require 42 files and five separate tests.\n")
        self.args.action, self.args.expected = "check", finish.sha(self.doc)
        self.assertIn("prose exceeds the reviewed budget", self.call(1)["failures"])

    def test_reviewed_growth_is_bound_to_the_draft_and_never_waives_a_new_increase(self):
        self.doc.write_text("The release needs a total of 42 files and five separate tests.\n")
        submit = self.density_plan()
        note = "Without separate, readers could run one test five times."
        first = submit("The release needs 42 files and five separate tests.", note)
        self.args.plan, self.args.expected = "repair1", first["sha"]
        self.args.issues = 1
        self.args.reviewed_growth = True
        self.args.brief = True
        def fix(line, growth="", rc=0):
            plan = Path(self.args.original).parent / (self.args.plan + ".json")
            plan.write_text(json.dumps(dict(synthesis=self.synthesis, growth=growth,
                edits=[[1,1,line]], responses=[1], spareCuts=[["exactly ", ""]])))
            return self.call(rc)
        for reason in ("", note):
            error = fix("The new release needs 42 files and five separate tests.", reason, 2)
            self.assertIn("1 above the reviewed 9", error["error"])
        self.assertEqual(self.args.expected, finish.sha(self.doc))
        second = fix("Require exactly 42 files and five separate tests.")
        self.assertEqual((second["prose"]["after"], second["growth"]), (8, note))
        self.args.plan, self.args.expected = "repair2", second["sha"]
        third = fix("Require 42 files and five separate tests.")
        self.assertNotIn("growth", third)
        self.args.plan, self.args.expected = "repair3", third["sha"]
        error = fix("Require exactly 42 files and five separate tests.", rc=2)
        self.assertIn("matching over-target repair", error["error"])

    def test_numbered_repairs_keep_the_submitted_meaning_and_report_only_necessary_growth(self):
        self.doc.write_text("The release needs a total of 42 files and five separate tests.\n")
        first = self.density_plan()("Require 42 files and five tests.")
        self.args.plan, self.args.expected, self.args.issues = "repair1", first["sha"], 1
        folder = Path(self.args.original).parent
        note = "L1: separate rules out five runs of one test."
        def fix(line, growth):
            path = folder / (self.args.plan + ".json")
            path.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,line]],
                responses=[1], growth=growth, spareCuts=[["separate ", ""]])))
            return self.call()
        line = "Require precisely 42 files and five separate tests."
        with self.assertRaisesRegex(ValueError, "7 by 1"):
            fix(line, "")
        self.assertEqual(finish.sha(self.doc), first["sha"])
        second = fix(line, note)
        self.assertEqual(self.doc.read_text().strip(), line)
        self.assertEqual(second["growth"], note)
        self.args.plan, self.args.expected = "repair2", second["sha"]
        third = fix("Require 42 files and five separate tests.", note)
        self.assertEqual(third["growth"], "")
        self.assertEqual(json.loads((folder/"repair2.json").read_text())["growth"], "")

    def test_density_repairs_share_unused_words_across_rounds(self):
        submit = self.density_plan()
        first = submit("42 files and five tests.")
        self.args.plan, self.args.expected = "repair1", first["sha"]
        second = submit("Require 42 files and five tests.")
        self.assertEqual(second["prose"]["after"], 6)
        self.assertEqual(second["growth"], "")
        self.args.plan, self.args.expected = "repair2", second["sha"]
        with self.assertRaisesRegex(ValueError, "budget 7.*Recover 1"):
            submit("Require precisely 42 files and five separate tests.")
        self.assertEqual(finish.sha(self.doc), second["sha"])
        third = submit("Require 42 files and five separate tests.")
        self.assertEqual(third["prose"]["after"], 7)
        self.assertEqual(third["growth"], "")
        self.assertNotIn("pendingCut", third)
        self.args.action, self.args.expected = "check", third["sha"]
        self.assertEqual(self.call()["failures"], [])

    def test_combined_feedback_and_budget_survive_an_exception(self):
        submit = self.density_plan()
        with self.assertRaisesRegex(ValueError, "restore protected values.*Recover 1 words"):
            submit("The release needs all files and five tests.")
        self.assertEqual(finish.sha(self.doc), self.args.expected)
        first = submit("The release needs 42 files and five tests.", "The reader needs the release context.")
        self.assertEqual(first["budget"], dict(target=7, remaining=-1))
        self.args.plan, self.args.expected = "repair1", first["sha"]
        second = submit("Require 42 files and five tests.")
        self.assertEqual(second["budget"], dict(target=7, remaining=1))
        self.args.action, self.args.expected, self.args.since = "check", second["sha"], None
        self.assertEqual(self.call()["budget"], second["budget"])

    def test_review_lines_must_exist_and_match_integer_positions(self):
        for lines in ([], [0], [1, 3], [True], ["1"]):
            with self.assertRaisesRegex(ValueError, "invalid local repair line"):
                finish.changed_passages("one\ntwo", "one\ntwo", lines)

    def test_budget_continuation_reuses_the_unapplied_plan_and_all_guards(self):
        submit = self.density_plan()
        with self.assertRaisesRegex(ValueError, "budget 7"):
            submit("The release needs 42 files and five tests.")
        original = self.doc.read_bytes()
        plan = Path(self.args.original).parent/"edit.json"
        prior = plan.read_bytes()
        cuts = self.root/"cuts.json"
        self.args.trim = str(cuts)
        for changes, error in [([["release","project"]], "shorten prose"),
                               ([["The release",""],["release needs","Run"]],"overlap"),
                               ([["The release needs 42","Run"]],"protected"),
                               ([["invented",""]],"exact match")]:
            cuts.write_text(json.dumps(dict(cuts=changes)))
            with self.assertRaisesRegex(ValueError, error):
                self.call()
            self.assertEqual(self.doc.read_bytes(),original)
            self.assertEqual(plan.read_bytes(),prior)
        cuts.write_text(json.dumps(dict(cuts=[["The release needs","Require"]])))
        first = self.call()
        self.assertEqual(first["budget"]["remaining"],1)
        self.assertEqual(self.doc.read_text(),"Require 42 files and five tests.\n")
        self.assertEqual(json.loads(plan.read_text())["sections"][0]["blocks"],[self.doc.read_text().strip()])
        self.args.expected = first["sha"]
        with self.assertRaisesRegex(ValueError, "unapplied"):
            self.call()
        self.args.action = "check"
        self.assertEqual(self.call()["failures"],[])

    def test_explicit_trim_supersedes_spare_cuts_on_rejected_plan(self):
        self.doc.write_text("The release needs a total of 42 files and five separate tests.\n")
        self.density_plan()
        plan = Path(self.args.original).parent / "edit.json"
        line = "The release needs exactly 42 files and five separate tests."
        plan.write_text(json.dumps(dict(synthesis=self.synthesis,
            sections=[dict(claims=[1], blocks=[line])], spareCuts=[["exactly ", ""]])))
        original = plan.read_bytes()
        with self.assertRaisesRegex(ValueError, "9 prose words, budget 7"):
            self.call()
        self.assertEqual(plan.read_bytes(), original)

        cuts = self.root / "cuts.json"
        self.args.trim = str(cuts)
        # Reapplying the optional cut would silently turn eight words into seven.
        cuts.write_text(json.dumps(dict(cuts=[["The release needs", "Require"]])))
        with self.assertRaisesRegex(ValueError, "8 prose words, budget 7"):
            self.call()
        self.assertEqual(plan.read_bytes(), original)
        self.assertEqual(finish.sha(self.doc), self.args.expected)

        cuts.write_text(json.dumps(dict(cuts=[["The release needs exactly", "Require"]])))
        self.assertEqual(self.call()["budget"], dict(target=7, remaining=0))
        self.assertEqual(self.doc.read_text(), "Require 42 files and five separate tests.\n")
        saved = json.loads(plan.read_text())
        self.assertEqual(saved["sections"][0]["blocks"], [self.doc.read_text().strip()])
        self.assertNotIn("appliedCuts", saved)

    def test_trim_substitutions_never_change_examples_or_claims(self):
        plan = dict(sections=[dict(claims=[1],blocks=["Two words. Two words.",[1,"old","new"],"More words."])])
        for old in ("Two words.", "old", "new", ""):
            with self.assertRaises(ValueError):
                finish.trim_blocks(plan, [[old,"word"]])
        finish.trim_blocks(plan,[["More","Fewer"],["Two words. Two","Three"]])
        self.assertEqual(plan["sections"][0],dict(claims=[1],blocks=["Three words.",[1,"old","new"],"Fewer words."]))

    def test_scoped_review_is_bound_to_the_actual_candidate_and_previous_hash(self):
        submit = self.density_plan()
        first = submit("Require 42 files and five tests.")
        self.args.plan, self.args.expected = "repair1", first["sha"]
        self.args.only_lines = "1"
        second = submit("Require 42 files and five separate tests.")
        self.args.action, self.args.expected = "check", second["sha"]
        self.args.since = first["sha"]
        review = self.call()
        self.assertEqual(review['since'], first['sha'])
        self.assertEqual(review["passages"], [dict(line=1, before="Require 42 files and five tests.",
            after="Require 42 files and five separate tests.", context=[])])
        self.args.since = second["sha"]
        with self.assertRaisesRegex(ValueError, "wrong repair baseline"):
            self.call()
        self.args.since = first["sha"]
        (Path(first['original']).parent/(first["sha"]+".before")).write_text("different")
        with self.assertRaisesRegex(ValueError, "stale repair baseline"):
            self.call()

    def test_scoped_deletions_keep_locations_and_cannot_hide_an_unreviewed_change(self):
        text = "One.\nTwo.\nThree.\n"
        draft = finish.patch_lines(text, [[2,2,""]], stable=True)
        self.assertEqual(draft, "One.\n\nThree.\n")
        self.assertEqual(finish.changed_passages(text, draft, [2]),
                         [dict(line=2, before="Two.", after="", context=[[1,"One."],[3,"Three."]])])
        for bad in ["Other.\nTwo.\nThree.\n","One.\nTwo.\nNew.\nThree.\n"]:
            with self.assertRaisesRegex(ValueError, "local repair"):
                finish.changed_passages(text, bad, [2])

    def test_new_typed_call_checked_before_repair_can_replace_the_article(self):
        code = '\n\n```typescript\nexport const logDebug = (message: string, data?: unknown): void => {};\n```\n'
        self.doc.write_text("This example deliberately has more words than the proposed logging example needs." + code)
        self.args.blog = self.args.snapshot = True
        base = self.prepare()
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent
        (folder/"edit.json").write_text(json.dumps(dict(synthesis=self.synthesis, sections=[
            dict(claims=[1], blocks=["Use the logger.",1])])))
        first = self.call()
        self.args.plan, self.args.expected, self.args.only_lines = "repair1",first['sha'],"1"
        for arg in ["user", "{}", "42", ""]:
            (folder/"repair1.json").write_text(json.dumps(dict(synthesis=self.synthesis,
                edits=[[1,1,"Use `logDebug("+arg+")`."]])))
            with self.assertRaisesRegex(ValueError, "logDebug.*requires a string"):
                self.call()
            self.assertEqual(finish.sha(self.doc), first["sha"])
        (folder/"repair1.json").write_text(json.dumps(dict(synthesis=self.synthesis,
            edits=[[1,1,'Use `logDebug("Failed", safeContext)`.']])))
        self.assertEqual(self.call()['failures'], [])

    def test_density_near_miss_gets_reader_review_but_cannot_skip_the_cut(self):
        self.doc.write_text(" ".join(["word"] * 32) + "\n")
        self.args.blog = self.args.snapshot = True
        self.args.context = json.dumps(dict(proseTarget=20))
        base = self.prepare()
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        folder = Path(base["original"]).parent
        def submit(n):
            line = " ".join(["word"] * n)
            body = (dict(sections=[dict(claims=[1], blocks=[line])]) if self.args.plan == "edit"
                    else dict(edits=[[1, 1, line]]))
            (folder / (self.args.plan + ".json")).write_text(json.dumps(dict(synthesis=self.synthesis, **body)))
            return self.call()
        with self.assertRaisesRegex(ValueError, "Recover 2"):
            submit(22)
        first = submit(21)
        self.assertEqual(first["pendingCut"], 1)
        self.args.action, self.args.expected = "check", first["sha"]
        self.assertEqual(self.call()["pendingCut"], 1)
        with patch.object(finish, "independent_review") as external:
            self.args.review = True
            self.assertIn("resolve the 1-word excess before independent review", self.call(1)["failures"])
            external.assert_not_called()
        self.args.review, self.args.audit = False, "unverified"
        with patch.object(finish, "audit_record") as audit:
            self.assertIn("resolve the 1-word excess before independent review", self.call(1)["failures"])
            audit.assert_not_called()
        self.args.audit = None
        self.args.action, self.args.plan = "revise", "repair1"
        with self.assertRaisesRegex(ValueError, "Recover 1"):
            submit(21)
        fixed = submit(20)
        self.assertNotIn("pendingCut", fixed)
        self.args.action, self.args.expected = "check", fixed["sha"]
        self.assertEqual(self.call()["failures"], [])

    def test_diagram_references_keep_markup_and_count_labels_only(self):
        card = '<div class="dt-card">\n  <div class="label">Clean <code>types</code></div>\n</div>'
        base = "Introduction\n\n" + card + "\n"
        self.assertEqual(finish.prose_words(base), 3)
        blocks = ["Introduction", {"diagram": 1}]
        plan = dict(sections=[dict(claims=[1], blocks=blocks)])
        self.assertEqual(finish.reconstruct(base, plan, 1), base)
        self.assertEqual(finish.example_order(base, plan["sections"]), [])
        for bad in ([], [card, card], [card.replace("Clean", "Other")], [{"diagram": True}]):
            blocks[1:] = bad
            with self.assertRaisesRegex(ValueError, "diagram"):
                finish.reconstruct(base, plan, 1)

    def test_integer_references_preserve_example_order_and_card_identity(self):
        card = '<div class="dt-card">\n  <div>One point</div>\n</div>'
        base = card + "\n"
        blocks = [1]
        plan = dict(sections=[dict(claims=[1], blocks=blocks)])
        self.assertEqual(finish.reconstruct(base, plan, 1), base)
        self.assertEqual(finish.example_order(base, plan["sections"]), [])
        blocks[:] = [2]
        with self.assertRaisesRegex(ValueError, "diagram"):
            finish.reconstruct(base, plan, 1)
        mixed = "```js\nx()\n```\n\n" + base
        blocks[:] = [1, {"diagram": 1}]
        self.assertEqual(finish.reconstruct(mixed, plan, 1), mixed)
        self.assertEqual(finish.example_order(mixed, plan["sections"]), finish.example_order(mixed))
        blocks[:] = [1, 1]
        with self.assertRaisesRegex(ValueError, "repeated example"):
            finish.reconstruct(mixed, plan, 1)

    def test_section_advice_deducts_card_words_once(self):
        plan = dict(sections=[dict(blocks=["word " * 500, {"diagram": 1}]), dict(blocks=["text " * 600])])
        feedback = finish.section_feedback(plan, 1200, 154)
        self.assertIn("Prose 1254, target 1200", feedback)
        self.assertIn("leaving 938 for writing", feedback)
        self.assertIn("500/426, 600/512", feedback)
        self.assertEqual(finish.section_feedback(plan, 1254, 154), "")

    def test_substantive_decisions_must_point_into_the_applied_draft(self):
        self.density_plan()
        self.args.findings = 1
        path = Path(self.args.original).parent / "edit.json"
        plan = dict(synthesis=self.synthesis, sections=[dict(claims=[1], blocks=["Require 42 files and five tests."])])
        for bad in ([], [["A different claim", "Corrected the count"]], [["42 files", ""]]):
            plan["decisions"] = bad
            path.write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError, "decisions"):
                self.call()
        plan["decisions"] = [["42 files", "Preserves the required file count"]]
        path.write_text(json.dumps(plan))
        result = self.call()
        self.args.action, self.args.expected = "check", result["sha"]
        self.assertEqual(self.call()["editorDecisions"], [[1, "Preserves the required file count"]])

    def test_reject_longer_prose_before_local_review_even_with_growth(self):
        import public_prose
        submit = self.density_plan()
        self.args.public = True
        before = self.doc.read_text()
        with patch.object(public_prose, "prepare") as local:
            with self.assertRaisesRegex(ValueError, "A growth note cannot waive this"):
                submit(before.strip() + " More words.", "Necessary for clarity")
            local.assert_not_called()
        self.assertEqual(self.doc.read_text(), before)

    def test_density_blocks_local_growth_past_target(self):
        import public_prose
        submit = self.density_plan()
        self.args.public = True
        extra = "The release needs 42 files and five tests.\n"
        with patch.object(public_prose, "prepare", return_value=(extra, dict(checked=1))):
            result = submit("Require 42 files and five separate tests.")
        self.assertEqual(result["prose"]["after"], 7)
        self.assertEqual(result["localChanges"], [])

    def test_prose_goal_is_local_to_this_rewrite(self):
        self.args.blog = True
        self.args.context = json.dumps(dict(proseTarget=6))
        base = self.prepare()
        folder = Path(base['original']).parent
        self.assertEqual(json.loads((folder/'manifest.json').read_text())['proseTarget'],6)
        self.args.action = 'revise'
        self.args.expected = base['sha']
        self.args.public = False
        self.args.plan = 'edit'
        plan = folder / 'edit.json'
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,self.doc.read_text().strip()+' Today.']])))
        with self.assertRaisesRegex(ValueError,'Aim for 6, about 4 fewer'):
            self.call()
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,'The release needs 42 files and five tests.']])))
        self.assertEqual(self.call()['prose']['after'],8)

    def test_prose_goal_cannot_change_settled_copy(self):
        self.args.blog = True
        self.args.settled = True
        self.args.context = json.dumps(dict(proseTarget=6))
        folder = Path(self.prepare()['original']).parent
        self.assertNotIn('proseTarget',json.loads((folder/'manifest.json').read_text()))

    def test_reduction_is_scoped_to_unsettled_source_articles(self):
        baseline=dict(blog=True,english='',settled=False)
        self.assertTrue(finish.shorter_blog(baseline))
        for change in (dict(settled=True),dict(english='original.md'),dict(blog=False)):
            self.assertFalse(finish.shorter_blog(dict(baseline,**change)))

    def test_review_includes_original_only_on_explicit_source_comparison(self):
        submit = self.density_plan()
        source = self.doc.read_text()
        draft = submit("Require 42 files and five tests.")
        self.args.action, self.args.expected, self.args.review = "check", draft["sha"], True
        for authorised in (False, True):
            self.args.compare_original = authorised
            with patch.object(finish.subprocess, "run", return_value=self.reply("NOT READY", ["gap"])) as cmd:
                self.call(1)
                payload = json.loads(cmd.call_args.kwargs["input"].split("Data follows as JSON.\n")[-1])
                self.assertIn("never infer its contents from the original link label", cmd.call_args.kwargs["input"])
                self.assertIn("Check each proposed replacement in the full paragraph", cmd.call_args.kwargs["input"])
                self.assertEqual(payload.get("original"), source if authorised else None)
                self.assertEqual(payload["candidate"], self.doc.read_text())
        self.args.focus = True
        with patch.object(finish.subprocess, "run") as cmd, self.assertRaisesRegex(ValueError, "full review"):
            self.call()
        cmd.assert_not_called()

    def test_personal_batch_requires_changed_lines_or_sourced_declines_before_applying(self):
        submit = self.density_plan()
        first = submit("Require 42 files and five tests.")
        self.args.plan, self.args.expected = "repair1", first["sha"]
        self.args.issues, self.args.track_lines = 3, True
        path = Path(first["original"]).parent / 'repair1.json'
        edit = dict(synthesis=self.synthesis, edits=[[1,1,"Require 42 files and five separate tests."]])
        for answers in [None, [1], [1,1,2], [1,1,"declined"], [1,True,1], [1,1,"L99 not in the original"]]:
            path.write_text(json.dumps(dict(edit,responses=answers)))
            with self.assertRaisesRegex(ValueError, "open repairs|edited line"):
                self.call()
            self.assertEqual(finish.sha(self.doc), first["sha"])
        path.write_text(json.dumps(dict(edit,responses=[1,1,"L1 already names the test count"])))
        self.assertEqual(self.call()['repairLines'], [1])
        with self.assertRaisesRegex(ValueError, "R1"):
            finish.check_responses(dict(edits=[[1,1,"Same."]],responses=[1]),1,"Same.","Same.","Same.",set())

    def test_partial_and_final_usage_never_overwrite_each_other(self):
        digest = "a"*64
        for focus, verdict, used in [(True, "CHECKED", 10), (False, "READY TO LOCK", 20)]:
            reply = self.reply(verdict, [])
            rows = list(map(json.loads, reply.stdout.splitlines()))
            rows[-1]["usage"] = {"input_tokens": used}
            reply.stdout = "\n".join(map(json.dumps, rows))
            with patch.object(finish.subprocess, "run", return_value=reply):
                finish.independent_review(self.root, digest, "Text.", "", focus=focus)
        self.assertEqual(json.loads((self.root/(digest+".focus.usage.json")).read_text())["input_tokens"],10)
        self.assertEqual(json.loads((self.root/(digest+".usage.json")).read_text())["input_tokens"],20)

    def test_tracked_correction_and_metadata_freeze(self):
        front = '---\ntitle: "A title"\nlocale: en\nstatus: candidate\n---\n\n'
        self.doc.write_text(front + 'This original sentence says that we need exactly 42 files.\n\n```js\nold()\n```\n')
        self.args.blog = self.args.snapshot = True
        base = self.prepare()
        folder = Path(base["original"]).parent
        self.args.snapshot = self.args.public = False
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.claims = base["baseSha"], 1
        (folder/'edit.json').write_text(json.dumps(dict(synthesis=self.synthesis,
            sections=[dict(claims=[1],blocks=["42 files.",1])])))
        first = self.call()
        self.args.plan, self.args.expected = "repair1", first['sha']
        self.args.track_lines = True
        code, = finish.example_order(self.doc.read_text())
        plan = dict(synthesis=self.synthesis, edits=[[10,10,"new()"]],
                    metadata={"title":["Limit of 42 files","Source L10 shows a limit"]})
        path = folder / 'repair1.json'
        path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, "fresh evidence"):
            self.call()
        plan["corrections"] = [[code,"API L10 uses new()"]]
        path.write_text(json.dumps(plan))
        second = self.call()
        self.assertEqual(second["repairLines"], [2,10])
        self.assertIn('title: "Limit of 42 files"', self.doc.read_text())
        self.args.plan, self.args.expected = "repair2", second['sha']
        (folder/'repair2.json').write_text(json.dumps(dict(synthesis=self.synthesis,edits=[[10,10,"more()"]])))
        with self.assertRaisesRegex(ValueError, "fresh evidence"):
            self.call()
        self.args.action, self.args.review, self.args.focus = "check", True, True
        with patch.object(finish.subprocess,'run',return_value=self.reply('CHECKED',[])):
            partial = self.call()['external']
        self.assertTrue(partial['record'].endswith('.focus.json'))
        self.assertNotIn('approvedSha',json.loads((folder/'manifest.json').read_text()))
        self.args.focus = False
        with patch.object(finish.subprocess,'run',return_value=self.reply('READY TO LOCK',[])):
            self.assertEqual(self.call()['external']['verdict'],'READY TO LOCK')
        self.args.action, self.args.review = "revise", False
        with self.assertRaisesRegex(ValueError, "frozen"):
            self.call()
        self.assertEqual(finish.sha(self.doc),second['sha'])

    def test_editorial_fields_protect_workflow_and_identity(self):
        base = '---\ntitle: "Old"\nstatus: candidate\nlocale: en\n---\nBody.'
        for key,value in [('title','New\nstatus: published'),('title',''),('heroAlt','missing'),
                          ('locale','es'),('status','published'),('title','new\rstatus: published')]:
            with self.assertRaisesRegex(ValueError,'metadata'):
                finish.editorial_metadata(base,{key:[value,'evidence']})
        with self.assertRaisesRegex(ValueError,'metadata'):
            finish.editorial_metadata(base,{'title':['new','']})

    def test_reconstruct_from_claims_preserves_quoted_examples_and_metadata(self):
        front = '---\ntitle: "A test title"\nlocale: en\n---\n\n'
        examples = '~~~js\nok()\n~~~\n\n> ```js\n> go()\n> ```\n'
        self.doc.write_text(front + 'This original sentence says that we need exactly 42 files.\n\n' + examples)
        self.args.snapshot = True
        base = self.prepare()
        folder = Path(base["original"]).parent
        materials = json.loads((folder / "materials.json").read_text())
        self.assertEqual(materials["title"], "A test title")
        self.assertEqual(list(materials["examples"].values()), examples.rstrip().split("\n\n"))
        self.assertNotIn("original sentence", str(materials))
        self.args.action, self.args.plan = "revise", "edit"
        self.args.snapshot, self.args.public = False, False
        self.args.expected, self.args.claims = base["baseSha"], 2
        plan = folder / 'edit.json'
        for change, error in [
            (dict(edits=[[5,5,"42 files."]]), "reconstruct"),
            (dict(sections=[dict(claims=[1],blocks=["42 files.",1,2])]), "missing claims"),
            (dict(sections=[dict(claims=[2,2],blocks=["42 files.",1,2])]), "repeated claim"),
            (dict(sections=[dict(claims=[1,2],blocks=["42 files.",1,1])]), "repeated example"),
            (dict(sections=[dict(claims=[1,2],blocks=["42 files.",1])]), "every example"),
            (dict(sections=[dict(claims=[1,2],blocks=["Files.",1,2])]), "protected values"),
        ]:
            plan.write_text(json.dumps(dict(synthesis=self.synthesis, **change)))
            with self.assertRaisesRegex(ValueError, error):
                self.call()
            self.assertEqual(finish.sha(self.doc),base["baseSha"])
        plan.write_text(json.dumps(dict(synthesis=self.synthesis,sections=[
            dict(claims=[2,1],blocks=["42 files.",1,2])])))
        self.call()
        self.assertEqual(self.doc.read_text(),front + "42 files.\n\n" + examples)

    def test_reconstructed_example_needs_its_own_correction(self):
        base = 'Text.\n\n```\nold\n```\n'
        plan = dict(sections=[dict(claims=[1], blocks=["Text.", [1,"old","new"]])], corrections=[[2,"proof"]])
        with self.assertRaisesRegex(ValueError,"matching protected"):
            finish.reconstruct(base,plan,1)
        plan["corrections"] = [[1,"proof"]]
        self.assertEqual(finish.reconstruct(base,plan,1),base.replace("old","new"))

    def test_reconstruct_matches_code_ids_with_frontmatter_and_repeated_snippets(self):
        front = '---\ntitle: "A test title"\nlocale: en\n---\n\n'
        base = front + 'Text.\n\n```\nold\n```\n\n```\nold\n```\n'
        ids = [i for i,v in enumerate(finish.inventory.extract(base),1) if v["kind"] == "code"]
        plan = dict(sections=[dict(claims=[1], blocks=["Text.", 1, [2,"old","new"]])], corrections=[[ids[1],"proof"]])
        self.assertEqual(finish.reconstruct(base,plan,1),base.rsplit("old",1)[0]+"new\n```\n")
        plan["corrections"] = [[ids[0],"proof"]]
        with self.assertRaisesRegex(ValueError, f"matching protected code ID {ids[1]}"):
            finish.reconstruct(base,plan,1)

    def test_settled_blog_snapshot_still_uses_line_edits(self):
        self.args.snapshot = self.args.blog = self.args.settled = True
        base = self.prepare()
        folder = Path(base["original"]).parent
        self.assertFalse((folder / "materials.json").exists())
        self.args.action, self.args.plan, self.args.expected = "revise","edit",base["baseSha"]
        self.args.snapshot, self.args.public = False, False
        (folder / "edit.json").write_text(json.dumps(dict(synthesis=self.synthesis,edits=[[1,1,"42 files and five tests."]])))
        self.call()
        self.assertEqual(self.doc.read_text(),"42 files and five tests.\n")


    def test_wait_returns_only_this_completed_edit_and_rejects_stale_results(self):
        base = self.prepare()
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.brief, self.args.public = base["sha"], True, False
        plan = Path(base["original"]).parent / "edit.json"
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,"42 files and five tests."]])))
        first = self.call()
        self.assertNotIn("lint", first)
        self.assertEqual(first["sha"], finish.sha(self.doc))
        self.args.action, self.args.operation = "wait", "edit"
        self.assertEqual(self.call(),first)
        with patch.object(finish.time,"monotonic",side_effect=[0,151]):
            self.args.operation = "repair1"
            self.assertEqual(self.call(),{"pending":True})
        self.args.operation = "edit"
        self.doc.write_text("Another change.")
        with self.assertRaisesRegex(ValueError,"stale completion"):
            self.call()
        self.args.expected = "../test"
        with self.assertRaisesRegex(ValueError,"invalid wait request"):
            self.call()

    def test_wait_reports_the_actual_rejection(self):
        base = self.prepare()
        self.args.action, self.args.plan = "revise", "edit"
        self.args.expected, self.args.brief, self.args.public = base["sha"], True, False
        plan = Path(base["original"]).parent / "edit.json"
        plan.write_text(json.dumps(dict(synthesis=self.synthesis, edits=[[1,1,"Missing count."]])))
        result = self.call(2)
        self.assertIn("protected",result["error"])
        self.args.action, self.args.operation = "wait", "edit"
        self.assertEqual(self.call(2),result)
        self.assertEqual(finish.sha(self.doc),base["sha"])


if __name__ == '__main__':
    unittest.main()
