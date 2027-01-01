"""Offline local review, delivery and refusal regression tests. Never call a model."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import public_prose as p

outgoing = p.module('outgoing-text')
finish = p.module('finish-doc')
SOURCE = 'If the import fails, we keep the copy for 14 days.'
EDIT = 'We keep the copy for 14 days if the import fails.'


class ReviewTests(unittest.TestCase):
    def test_public_prose_ignores_only_private_plans_and_card_interiors(self):
        card = '<div class="dt-card">\n  <div>Clean types, minimal <code>any</code></div>\n' + SOURCE + '\n</div>'
        for html in (True, False):
            text = card + '\n\n' + EDIT
            parts = list(p.passages(text, html))
            self.assertEqual([v for _, v in parts], [EDIT])
            self.assertEqual(text[parts[0][0]:], EDIT)
        plan = dict(synthesis=dict(question='Q', answer='A', organisation='O', consolidation='C'),
                    sections=[dict(claims=[1], blocks=[card])])
        path = self.root / 'plans/edit.json'
        path.parent.mkdir()
        def copy(data):
            return list(outgoing.public_inputs('Write', dict(file_path=str(path), content=json.dumps(data)), self.root))
        self.assertEqual(copy(plan), [])
        path.write_text(json.dumps(plan))
        self.assertEqual(list(outgoing.public_inputs('Edit', dict(file_path=str(path), new_string=card), self.root)), [])
        self.assertEqual(copy(dict(description=SOURCE))[0][0], SOURCE)
        path = path.with_name('repair1.json')
        self.assertEqual(copy(dict(synthesis=plan['synthesis'], edits=[[1, 1, card]])), [])
        path = path.with_name('cuts.json')
        self.assertEqual(copy(dict(cuts=[[card, EDIT]])), [])
        path = path.with_name('site.json')
        self.assertEqual(copy(dict(title=SOURCE))[0][0], SOURCE)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(p.http.client, 'HTTPConnection')
        self.http = transport.start()
        self.addCleanup(transport.stop)
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200

    @staticmethod
    def answer(value, **extra):
        data = dict(model=p.MODEL, done=True, done_reason='stop', message={'content':json.dumps(value)})
        data.update(extra)
        return json.dumps(data).encode()

    def pair(self, text=EDIT, vote=True):
        self.response.read.side_effect = [self.answer({'p0':text}), self.answer({'p0':vote})]

    def hook(self, tool, **data):
        result = outgoing.check(dict(hook_event_name='PreToolUse',cwd=str(self.root),
                                     tool_name=tool, tool_input=data))
        output = result['hookSpecificOutput'] if result else {}
        self.assertNotEqual(output.get('permissionDecision'), 'allow')
        return output

    def test_loopback_two_fresh_requests_no_tools(self):
        self.pair()
        self.assertEqual(p.prepare(SOURCE)[0], EDIT)
        self.assertEqual(self.http.call_count, 2)
        for call in self.http.call_args_list:
            self.assertEqual(call.args, ('127.0.0.1',11434))
        for call in self.http.return_value.request.call_args_list:
            self.assertEqual(call.args[:2], ('POST','/api/chat'))
            payload = json.loads(call.args[2])
            self.assertEqual(payload['model'], p.MODEL)
            self.assertEqual(payload['tools'], [])
            self.assertFalse(payload['stream'])
            self.assertEqual([m['role'] for m in payload['messages']], ['system','user'])
        self.assertEqual(p.prepare(EDIT)[1]['checked'], 0)
        self.assertEqual(self.http.call_count, 2)
        self.assertNotIn('import', p.ledger().read_text())
        self.assertEqual(p.ledger().stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(p.pending(SOURCE, p.checked())), 1)

    def test_review_veto(self):
        self.pair('We keep the copy for 14 days if the import succeeds.', False)
        result, report = p.prepare(SOURCE)
        self.assertEqual(result, SOURCE)
        self.assertEqual(report,dict(checked=1,changed=0,retained=1,watermark='unverified'))

    def test_mechanical_veto_precedes_vote(self):
        for bad in (EDIT.replace('14','15'), EDIT.replace('days','weeks'), EDIT+'\\n', EDIT+'<script>',
                    EDIT.replace('keep','never keep'), 'A', EDIT+'!', EDIT.replace('copy','co\u200bpy')):
            with self.subTest(bad=bad):
                self.pair(bad)
                self.assertEqual(p.prepare(SOURCE, seen=set())[0],SOURCE)
                self.assertEqual(self.http.call_count, 1)
                self.http.reset_mock()

    def test_labelled_values_move_with_their_clauses_only(self):
        original = 'If step 3 fails, we keep the copy for 14 days.'
        moved = 'We keep the copy for 14 days if step 3 fails.'
        self.assertTrue(p.safe(original,moved))
        self.assertFalse(p.safe(original,'We keep the copy for 3 days if step 14 fails.'))
        self.assertFalse(p.safe(original,moved.replace('step','section')))
        self.assertFalse(p.safe(original,moved.replace('14 days','14 hours')))
        self.assertFalse(p.safe('Move 3 to 14.', 'Move 14 to 3.'))

    def test_protect_code_inside_markdown_and_commit_conventions(self):
        code = '<pre>\n'+SOURCE+'\n</pre>\n'
        self.assertEqual(list(p.passages(code)),[])
        commit='🔧 fix(deploy): '+SOURCE
        self.pair()
        self.assertEqual(p.prepare(commit)[0],'🔧 fix(deploy): '+EDIT)

    def test_technical_preservation(self):
        for literal in ('`build`', '“copy me exactly”','https://test.dev/path','[File](page.md)',
                        'ABC-123', 'Qwen', 'Slack', '3.2.1', 'three', '@alice', 'only', 'around'):
            source = 'Please keep '+literal+' in the original document.'
            self.assertFalse(p.safe(source, source.replace(literal,'other')), literal)

    def test_markdown_exclusions_and_structure(self):
        self.pair()
        guard = ('---\nlocale: en\ntitle: A title that stays\n---\n# A heading that stays\n'
                 '> An approved quote stays\n```\n'+SOURCE+'\n```\n| Here is a table |\n')
        text = guard + '\n- '+SOURCE+'\r\n'
        self.assertEqual(p.prepare(text)[0], guard+'\n- '+EDIT+'\r\n')
        self.assertNotIn('approved quote',str(self.http.return_value.request.call_args_list))

    def test_locked_and_malformed_inputs(self):
        with self.assertRaises(p.Unavailable):
            p.prepare('---\nstatus: locked\n---\n'+SOURCE)
        with self.assertRaises(p.Unavailable):
            p.prepare(SOURCE+'\0')
        self.http.assert_not_called()

    def test_accept_only_exact_json(self):
        for invalid in [b'bad',self.answer({'p0':EDIT},done_reason='length'), self.answer({'p0':EDIT},done=False),
                        self.answer({'p0':EDIT},model='other'),self.answer({'p0':EDIT},remote_host='x'),
                        self.answer({'p1':EDIT}),self.answer({'p0':EDIT,'p1':EDIT}), self.answer({'p0':True}),
                        self.answer({'p0':EDIT},message={'tool_calls':[{'name':'fake'}],'content':'{}'})]:
            self.response.read.return_value=invalid
            with self.assertRaises(p.Unavailable):
                p.prepare(SOURCE)
        self.assertFalse(p.ledger().exists())
        self.pair(EDIT, 'true')
        with self.assertRaises(p.Unavailable):
            p.prepare(SOURCE)

    def test_local_unavailable_blocks_untouched(self):
        self.http.return_value.request.side_effect=ConnectionRefusedError()
        result = self.hook('mcp__jira__add_comment',commentBody=SOURCE)
        self.assertEqual(result['permissionDecision'],'deny')
        self.assertNotIn('updatedInput',result)
        self.assertNotIn(SOURCE,str(result))
        self.assertFalse(p.ledger().exists())

    def test_no_redirect_or_late_response(self):
        self.response.status=307
        with self.assertRaises(p.Unavailable):
            p.prepare(SOURCE)
        self.assertEqual(self.http.call_count, 1)
        with self.assertRaises(p.Unavailable):
            p.ask({'p0': SOURCE},'en', False, time.monotonic()-1)
        self.assertEqual(self.http.call_count, 1)

    def test_draft_only_autoreplacement_with_backup_and_unicode(self):
        self.pair()
        output = self.hook('Write',file_path='draft.md',content=SOURCE.replace('copy','co\u200bpy'))
        self.assertEqual(output['updatedInput'],dict(file_path='draft.md',content=EDIT))
        self.assertNotIn('permissionDecision',output)
        backup, = list(p.root().glob('public-*/original.md'))
        self.assertEqual(backup.read_text(), SOURCE)
        self.assertEqual(backup.parent.stat().st_mode & 0o777,0o700)

    def test_jira_and_git_do_not_swap_at_delivery(self):
        for tool, data in [('mcp__atlassian__addCommentToJiraIssue',dict(commentBody=SOURCE)),
                           ('mcp__jira__update_issue',dict(fields=dict(description=SOURCE))),
                           ('mcp__slack__post_message',dict(text=SOURCE)),
                           ('mcp__gmail__send_email',dict(body=SOURCE)),
                           ('mcp__github__create_pull_request',dict(body=SOURCE)),
                           ('Bash',dict(command='git commit -m "'+SOURCE+'"'))]:
            self.pair()
            out = self.hook(tool,**data)
            self.assertEqual(out['permissionDecision'],'deny')
            self.assertNotIn('updatedInput',out)
            self.assertNotIn(SOURCE,str(out))
            self.assertIn('candidate',out['permissionDecisionReason'])
        self.assertEqual(self.hook('mcp__jira__update_issue',fields=dict(description=EDIT)),{})

    def test_rich_jira_preserves_fields(self):
        self.pair()
        payload = {'type':'doc','content':[{'type':'codeBlock','content':[{'text':SOURCE}]},
                                           {'type':'paragraph','content':[{'text':SOURCE}]}]}
        before=json.dumps(payload)
        out=self.hook('mcp__jira__add_comment',issueKey='A-1',commentBody=payload)
        self.assertEqual(out['permissionDecision'],'deny')
        self.assertEqual(json.dumps(payload),before)
        self.assertEqual(self.http.call_count,2)

    def test_long_draft_staged_before_network(self):
        text = (SOURCE+'\n\n')*50
        out=self.hook('Write',file_path='article.md',content=text)
        self.assertEqual(out['permissionDecision'],'deny')
        self.assertIn('public_prose.py',out['permissionDecisionReason'])
        original,=p.root().glob('public-*/draft.md')
        self.assertEqual(original.read_text(),text)
        self.http.assert_not_called()

    def test_existing_edit_does_not_change_unrelated_text(self):
        self.pair()
        path=self.root/'draft.md'
        path.write_text('The first line stays untouched.\nReplace this.\n')
        out=self.hook('Edit',file_path=str(path),old_string='Replace this.',new_string=SOURCE)
        self.assertEqual(out['permissionDecision'],'deny')
        self.assertNotIn('updatedInput',out)
        self.assertNotIn('first line',str(self.http.return_value.request.call_args_list))
        self.assertIn('Replace this.',path.read_text())

    def test_html_and_ui(self):
        self.pair()
        html='<script>'+SOURCE+'</script><p>'+SOURCE+'</p>'
        out=self.hook('Write',file_path='page.html',content=html)
        self.assertEqual(out['updatedInput']['content'],'<script>'+SOURCE+'</script><p>'+EDIT+'</p>')
        self.pair()
        out=self.hook('Write',file_path='page.tsx',content='const page = <p>'+SOURCE+'</p>')
        self.assertEqual(out['permissionDecision'],'deny')

    def test_local_files_and_lookups_skipped(self):
        for file in ('main.py','CLAUDE.md','SKILL.md','.wiki/log.md','tests/fixture.md','.claude/log.txt'):
            self.assertEqual(self.hook('Write',file_path=file,content=SOURCE),{})
        self.assertEqual(self.hook('mcp__jira__get_comment',text=SOURCE),{})
        self.assertEqual(self.hook('mcp__rag__log_action',description=SOURCE),{})
        self.assertEqual(self.hook('Bash',command='echo "'+SOURCE+'"'),{})
        self.http.assert_not_called()

    def test_translations(self):
        for lang,text,bad in [('es','Abre el enlace si quieres probar la app.','Abre el enlace si querés probar la app.'),
                              ('ca','Obre el fitxer si vols provar el canvi.','Obre el arxiu si vols provar el canvi.'),
                              ('tl','Buksan ang file para makita ang error.','Buksan ang file upang makita ang error.')]:
            self.pair(bad)
            draft='---\nlocale: '+lang+'\n---\n'+text
            self.assertEqual(p.prepare(draft)[0],draft)
            request=json.loads(self.http.return_value.request.call_args.args[2])
            self.assertIn(p.LOCALES[lang],request['messages'][0]['content'])
            self.assertFalse(p.safe(text,bad,lang))

    def test_opaque_ledger_does_not_approve_new_text(self):
        p.remember([SOURCE])
        self.assertEqual(p.pending(SOURCE,p.checked()),[])
        self.assertEqual(len(p.pending(SOURCE+' We have a backup.',p.checked())),1)
        self.assertEqual(len(p.pending(SOURCE+'\n'+EDIT,p.checked())),1)


if __name__ == '__main__':
    unittest.main()
