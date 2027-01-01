"""Offline fixtures for outgoing text, including real hook JSON and document checks."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
HOOK = HERE / 'outgoing-text.py'
spec = importlib.util.spec_from_file_location('outgoing_text', HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class OutgoingTests(unittest.TestCase):
    def test_coordinator_plan_needs_the_private_edit_shape(self):
        text = json.dumps(dict(synthesis=dict(question="why", answer="yes", organisation="test",
                                              consolidation="one line"), edits=[[1, 1, "Use three."]]))
        self.assertTrue(hook.private_plan(Path("repair6.json"), text))
        for step in (7, 8, 9, 10):
            self.assertTrue(hook.private_plan(Path(f"repair{step}.json"), text))
            self.assertFalse(hook.private_plan(Path(f"repair{step}.json"), '{}'))
        self.assertFalse(hook.private_plan(Path("repair11.json"), text))
        self.assertFalse(hook.private_plan(Path("repair6.json"), '{"title":"Use three."}'))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def call(self, tool, **data):
        result = hook.check(dict(cwd=str(self.root), tool_name=tool, tool_input=data))
        if result:
            output = result['hookSpecificOutput']
            self.assertEqual(output['hookEventName'], 'PreToolUse')
            self.assertNotEqual(output.get('permissionDecision'), 'allow')
            return output

    def denied(self, tool, **data):
        result = self.call(tool, **data)
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertNotIn('updatedInput', result)
        self.assertNotIn('confidential',result['permissionDecisionReason'])

    def test_real_json_protocol(self):
        for tool, data in [('Write',dict(file_path='page.md',content='Read\u200b on')),
                           ('mcp__atlassian__addCommentToJiraIssue',dict(commentBody='Read\u200b on'))]:
            p = subprocess.run([sys.executable,'-B',str(HOOK)], input=json.dumps(dict(
                tool_name=tool,tool_input=data,cwd=str(self.root))), text=True, capture_output=True, check=True)
            out=json.loads(p.stdout)['hookSpecificOutput']
            self.assertEqual(set(out), {'hookEventName','updatedInput'})
            self.assertIn('Read on', out['updatedInput'].values())
            self.assertFalse(p.stderr)

    def test_new_markdown_preserves_structure(self):
        protected = ('---\nslug: un\u200bchanged\n---\n'
                     '`a\u200bb` [link](https://site.test/a\u200bb)\n'
                     '```js\nlet x="a\u200bb"\n```\n'
                     '> verbatim\u200b quote\n“Quoted\u200b text”\n'
                     'URL https://example.org/a\u200bb\n$y\u2062z$')
        dirty = '## Re\u200bport\r\n\r\nA\u00a0sentence wi\u00adth narrow\u202fspaces'
        data = self.call('Write',file_path='report.md', content=protected+'\n'+dirty)
        clean = data['updatedInput']['content']
        self.assertEqual(clean, protected+'\n## Report\r\n\r\nA sentence with narrow spaces')
        self.assertIsNone(self.call('Write',file_path='report.md',content=clean))

    def test_preserve_multilingual_and_emoji(self):
        for text in ['👨\u200d👩\u200d👧', '❤️\u200d🔥', '🏳️\u200d🌈','1\ufe0f\u20e3',
                     '\U0001f3f4\U000e0067\U000e0062\U000e007f', 'می\u200cروم', 'क्\u200dष',
                     '字\U000e0100', 'ไทย\u200bไทย', '\u2067שלום\u2069', '\u202bשלום\u202c',
                     '10\u00a0kg', '1\u202f234', 'Bonjour\u202f!', 'a\u0301', 'a\u2062b',
                     '£12', 'català', 'A\ue010B', 'help → next', '\ufeffText']:
            with self.subTest(text=ascii(text)):
                self.assertIsNone(self.call('Write',file_path='text.txt',content=text))

    def test_controls(self):
        for cp in [0x200b,0x200c,0x200d,0xfeff,0x2060,0x2065,0xe0061,0x202e,0x202c,0xfe0f,0xe0112,0xffff]:
            with self.subTest(cp=cp):
                result=self.call('Write',file_path='post.md',content='a'+chr(cp)+'b')
                self.assertEqual(result['updatedInput']['content'],'ab')

    def test_jira_rich_text(self):
        safe = [{'type':'codeBlock','content':[{'type':'text','text':'x\u200by'}]},
                {'type':'text','text':'x\u200by','marks':[{'type':'code'}]},
                {'type':'mention','attrs':{'text':'x\u200by'}}]
        data = self.call('mcp__jira__add_comment',issueKey='X-1',commentBody={
            'type':'doc','content':safe+[{'type':'paragraph','content':[{'type':'text','text':'Use\u202fthis'}]}]})
        updated=data['updatedInput']
        self.assertEqual(updated['issueKey'],'X-1')
        self.assertEqual(updated['commentBody']['content'][:-1],safe)
        self.assertEqual(updated['commentBody']['content'][-1]['content'][0]['text'],'Use this')

    def test_outward_channels(self):
        for name,key in [('slack__post_message','text'),('gmail__send_email','subject'),
                         ('github__create_pull_request','body'),('jira__update_issue','description'),
                         ('github__create_commit','commit_message'),('x__reply','message')]:
            data = self.call('mcp__'+name, **{key:'A\u200bB'}, destination='user\u200bname')
            self.assertEqual(data['updatedInput'],{key:'AB','destination':'user\u200bname'})

    def test_lookups_and_nonprose(self):
        for tool in ['mcp__jira__get_comments','mcp__rag__log_action','mcp__slack__search_messages','Read']:
            self.assertIsNone(self.call(tool,text='a\u200bb'))
        self.assertIsNone(self.call('Bash',command="grep 'A\u200bB' src"))
        self.assertIsNone(self.call('Write',file_path='main.py',content='a\u200bb'))
        self.assertIsNone(self.call('Edit',file_path='draft.md',old_string='o\u200bld',new_string='old'))

    def test_edits_never_rewrite_match_or_commands(self):
        self.denied('Edit',file_path='draft.md',old_string='hello',new_string='he\u200bllo')
        self.denied('MultiEdit',file_path='draft.md',edits=[dict(old_string='old',new_string='he\u200bllo')])
        (self.root/'post.md').write_text('~~~\nexample\n~~~\n')
        self.assertIsNone(self.call('Edit',file_path='post.md',old_string='example',new_string='a\u200bb'))

    def test_web_copy_including_short_pages(self):
        for suffix,source in [('html','<button aria-label="Try\u200b it">Go</button>'),
                              ('tsx','<p>New\u200b copy</p>'),('js','const label = "Try\u200b it";'),
                              ('astro','<p>Try\u200b it</p>'),('vue','<p>Try\u200b it</p>'),
                              ('json','{"heading":"Try\u200b it"}'),('mdx','Hello\u200b there')]:
            self.denied('Write',file_path='page.'+suffix,content=source)
            self.denied('Edit',file_path='page.'+suffix,old_string='old',new_string=source)

    def test_inline_commit_messages_and_cli(self):
        for cmd in ["git -C repo commit -am 'fix\u200b typo'","git commit -m \"$(cat <<'EOF'\nfix\u200b typo\nEOF\n)\"",
                    "echo 'a\u200bb' | pbcopy", "gh pr comment 1 --body 'confidential\u200b message'",
                    "git commit -m 'one' -m 'two\u200b'"]:
            self.denied('Bash',command=cmd)
        self.assertIsNone(self.call('Bash',command="git commit -m '🎨 style(ui): Update heading'"))

    def test_file_backed_text(self):
        path=self.root/'with space.md'
        path.write_text('confidential\u200b sentence')
        original=path.read_bytes()
        for cmd in ['git commit -F "with space.md"','gh pr create --body-file="with space.md"',
                    'pbcopy < "with space.md"', 'cat "with space.md" | pbcopy']:
            self.denied('Bash',command=cmd)
        self.denied('SendUserFile',files=[str(path)])
        self.denied('Artifact',file_path=str(path),action='publish')
        self.assertEqual(original,path.read_bytes())
        path.write_text('clean')
        self.assertIsNone(self.call('Bash',command='git commit -F "with space.md"'))

    def test_no_device_or_symlink_reads(self):
        (self.root/'alias').symlink_to('/dev/zero')
        os.mkfifo(self.root/'pipe')
        for path in ['alias','pipe','missing']:
            self.denied('Bash',command='git commit -F '+path)

    def test_stop_one_retry(self):
        event=dict(hook_event_name='Stop',last_assistant_message='Text\u200b for the reader')
        self.assertEqual(hook.check(event)['decision'],'block')
        self.assertIsNone(hook.check(dict(event,stop_hook_active=True)))
        self.assertIsNone(hook.check(dict(event,last_assistant_message='`a\u200bb`')))

    def test_lint_and_finish_use_same_hits(self):
        path=self.root/'doc.md'
        path.write_text('A\n\nA\u200bB `x\u200by`')
        for script,opts in [('writing-lint.py',['--json']),('finish-doc.py',['prepare'])]:
            env = dict(os.environ, HOME=str(self.root))
            if script=='finish-doc.py':
                (self.root/'.wiki').symlink_to(Path.home()/'.wiki')
            p=subprocess.run([sys.executable,'-B',str(HERE/script),*opts,str(path)],
                             text=True,capture_output=True,check=True,env=env if opts==['prepare'] else None)
            result=json.loads(p.stdout)
            lint=result['lint'] if 'lint' in result else result['files'][0]['hits']
            self.assertEqual([(h['line'],h['text']) for h in lint if h['kind']=='unicode'],[(3,'U+200B')])

    def test_translation_round_trips(self):
        for text in ['¿Cómo funciona la migración?', 'La instal·lació és ràpida.', 'Gumagana rin ito sa iOS.']:
            for mark in ['\u200b','\u00ad','\ufeff','\U000e0061']:
                changed = text[:3]+mark+text[3:]
                self.assertEqual(hook.apply(changed,hook.scan(changed)),text)

    def test_human_facing_metadata(self):
        text = '---\ntitle: "New\u200b title"\nslug: un\u200bchanged\n---\nBody'
        self.denied('Write',file_path='article.md',content=text)
        self.assertIsNone(self.call('Write',file_path='article.md',content=text.replace('New\u200b','New')))

    def test_html_entity_and_protected_web_regions(self):
        for value in ['&#8203;', '&#x200b;', '&ZeroWidthSpace;']:
            self.denied('Write',file_path='page.html',content='<p>Use'+value+' this</p>')
        safe = '<pre>`a\u200bb`</pre><a href="https://example.org/a\u200bb">Help</a>'
        self.assertIsNone(self.call('Write',file_path='page.html',content=safe))
        self.assertIsNone(self.call('Write',file_path='page.ts',content='const key\u200dKey = 1;'))

    def test_no_rewriting_code_payloads(self):
        self.denied('mcp__github__create_or_update_file',path='app.js',content='const label = "Go\u200b now"')
        self.assertIsNone(self.call('mcp__jira__add_comment',commentBody='`foo\u200bbar`'))
        self.assertIsNone(self.call('mcp__jira__add_comment',commentBody='{{foo\u200bbar}}'))
        self.assertIsNone(self.call('mcp__jira__add_comment',commentBody='“original\u200b copy”'))

    def test_audit_generated_text(self):
        path=self.root/'generated.html'
        path.write_text('<p>Català&#x200B; confidencial</p>')
        p=subprocess.run([sys.executable,'-B',str(HOOK),'--check',str(path)],capture_output=True,text=True)
        self.assertEqual(p.returncode,1)
        self.assertIn('U+200B',p.stdout)
        self.assertNotIn('confidencial',p.stdout)
        self.assertEqual(path.read_text(),'<p>Català&#x200B; confidencial</p>')
        p=subprocess.run([sys.executable,'-B',str(HOOK),'--check','-'],input='Instal·lació',capture_output=True,text=True)
        self.assertEqual(p.returncode,0)

    stock = 'Moreover, our revolutionary service plays a vital role in the community. ' * 10

    def test_style_scores_and_sample_limits(self):
        measure = hook.prose_style.measure
        self.assertEqual(measure(self.stock)['score'], 0.8875)
        self.assertEqual(measure(self.stock)['tier'], 'high')
        self.assertEqual(measure(self.stock)['watermark'], 'unverified')
        self.assertEqual(measure('We moved the release to Monday. ' * 20)['tier'], 'medium')
        self.assertIsNone(measure('word ' * 29)['score'])
        self.assertIsNotNone(measure('word ' * 30)['score'])
        self.assertEqual(measure('read ' * 105)['tier'], 'low')
        self.assertEqual(measure('read ' * 105)['watermark'], 'unverified')

    def test_style_channels(self):
        path = self.root/'note.md'
        path.write_text(self.stock)
        transcript = self.root/'transcript.jsonl'
        transcript.write_text('')
        for tool, data in [
            ('Write',dict(file_path='new.md',content=self.stock)),
            ('Write',dict(file_path='note.md',content=self.stock)),
            ('Edit',dict(file_path='draft.md',new_string=self.stock)),
            ('MultiEdit',dict(file_path='draft.md',edits=[dict(new_string=self.stock[:350]),
                                                          dict(new_string=self.stock[350:])])),
            ('Write',dict(file_path='page.tsx',content='<p>'+self.stock+'</p>')),
            ('Write',dict(file_path='page.html',content='<img alt="'+self.stock+'">')),
            ('Write',dict(file_path='page.json',content=json.dumps(dict(description=self.stock)))),
            ('mcp__jira__add_comment',dict(commentBody={'type':'doc','content':[
                {'type':'text','text':self.stock[:350]},{'type':'text','text':self.stock[350:]}]})),
            ('mcp__slack__post_message',dict(text=self.stock)),
            ('mcp__gmail__send_email',dict(bodyHtml='<p>'+self.stock+'</p>')),
            ('mcp__github__create_commit',dict(commit_message=self.stock)),
            ('Bash',dict(command='git commit -am "'+self.stock+'"')),
            ('Bash',dict(command="git commit -m \"$(cat <<'EOF'\n"+self.stock+"\nEOF\n)\"")),
            ('Bash',dict(command='git commit -F note.md')),
            ('Bash',dict(command='gh pr comment 1 --body "'+self.stock+'"')),
            ('Bash',dict(command='echo "'+self.stock+'" | pbcopy')),
            ('Artifact',dict(file_path='note.md')),
            ('SendUserFile',dict(files=['note.md']))]:
            with self.subTest(tool=tool):
                response = hook.check(dict(cwd=str(self.root),tool_name=tool,tool_input=data,
                                           transcript_path=str(transcript)))['hookSpecificOutput']
                self.assertEqual(response['permissionDecision'], 'deny')
                self.assertIn('Review formulaic prose',response['permissionDecisionReason'])
                self.assertNotIn('updatedInput',response)
        self.assertEqual(path.read_text(),self.stock)

    def test_missing_transcript_allows_advice_without_a_retry_loop(self):
        result = self.call('mcp__jira__add_comment',commentBody=self.stock+'Read\u200b on')
        self.assertIn('Review formulaic prose', result['additionalContext'])
        self.assertEqual(result['updatedInput']['commentBody'],self.stock+'Read on')
        self.assertNotIn('permissionDecision',result)

    def test_style_ignores_protected_content(self):
        for body in ['~~~\n'+self.stock+'\n~~~', '`'+self.stock+'`', '“'+self.stock+'”',
                     '> '+self.stock, '---\nsecret: '+self.stock+'\n---\nText']:
            self.assertIsNone(self.call('Write',file_path='draft.md',content=body))
        (self.root/'draft.md').write_text('~~~\nexample\n~~~')
        self.assertIsNone(self.call('Edit',file_path='draft.md',old_string='example',new_string=self.stock))
        self.assertIsNone(self.call('mcp__jira__get_comment',text=self.stock))
        self.assertIsNone(self.call('mcp__jira__add_comment',commentBody={'type':'codeBlock','text':self.stock}))
        self.assertIsNone(self.call('Write',file_path='page.html',
                                   content='<script>'+self.stock+'</script><pre>'+self.stock+'</pre>'))
        self.assertIsNone(self.call('Bash',command='grep "'+self.stock+'" notes'))

    def test_one_style_retry_preserves_unicode_and_permissions(self):
        path = self.root/'session.jsonl'
        path.write_text('')
        call = dict(tool_name='mcp__slack__post_message',transcript_path=str(path),
                    tool_input=dict(channel='C1',text=self.stock+' Read\u200b on'))
        def invoke():
            output = subprocess.run([sys.executable,'-B',str(HOOK)],input=json.dumps(call),
                                    capture_output=True,text=True,check=True)
            return json.loads(output.stdout)['hookSpecificOutput'] if output.stdout else {}
        first = invoke()
        self.assertEqual(first['permissionDecision'],'deny')
        self.assertNotIn(self.stock,first['permissionDecisionReason'])
        path.write_text(json.dumps(dict(type='user',message=dict(content=[
            dict(type='tool_result',content=first['permissionDecisionReason'])])))+'\n')
        retry = invoke()
        self.assertEqual(set(retry),{'hookEventName','updatedInput'})
        self.assertEqual(retry['updatedInput'],dict(channel='C1',text=self.stock+' Read on'))
        call['tool_input']['channel']='C2'
        self.assertEqual(invoke()['permissionDecision'],'deny')
        call['tool_input']['channel']='C1'
        path.write_text(path.read_text()+json.dumps(dict(type='user',message=dict(content='New task')))+'\n')
        self.assertEqual(invoke()['permissionDecision'],'deny')
        call['tool_input']['text']='The build passed.'
        self.assertEqual(invoke(),{})

    def test_stop_style_is_bounded(self):
        call=dict(hook_event_name='Stop',last_assistant_message=self.stock+'\u200b')
        response=hook.check(call)
        self.assertEqual(response['decision'],'block')
        self.assertIn('U+200B',response['reason'])
        self.assertIn('formulaic',response['reason'])
        self.assertIsNone(hook.check(dict(call,stop_hook_active=True)))

    def test_stop_rejects_recollection_in_place_of_a_check(self):
        for phrase in ['from my knowledge', 'From my own knowledge', 'from general knowledge', 'from memory',
                       'from my memory', 'from recollection', 'my recollection', 'to my knowledge',
                       'to the best of my knowledge', 'as far as I know', 'as far as I am aware',
                       'as far as I\'m aware', 'as far as I’m aware', 'as I recall', 'if I recall',
                       'if memory serves', 'I seem to recall', 'I recall that', 'off the top of my head',
                       'IIRC', 'afaik', 'not checked', 'not checked today', 'haven\'t checked', 'haven’t checked',
                       'have not checked', 'didn\'t check', 'didn’t check', 'did not check', 'unchecked claim',
                       'not verified', 'unverified', 'haven\'t verified', 'have not verified', 'from my\nmemory']:
            with self.subTest(phrase=phrase):
                response = hook.check(dict(hook_event_name='Stop',
                                           last_assistant_message='It works that way, '+phrase+'.'))
                self.assertEqual(response['decision'], 'block')
                self.assertIn('recollection in place of a check', response['reason'])
                self.assertIn('("', response['reason'])

    def test_stop_allows_stated_gaps_quotes_code_and_block_quotes(self):
        for text in ['The build passed and the log shows 28 tests.',
                     'The blur is not tested and needs a real phone.', 'The blur is untested.',
                     'The claim is not proven.', 'The claim is unproven.', 'That is not yet tried.',
                     'He asked about "from my knowledge" and I saved the rule.',
                     'He asked about “as far as I know” and I saved the rule.',
                     'The rule matches ‘IIRC’.', 'The rule matches `not verified`.',
                     '```\nfrom memory\n```\nDone.', '~~~text\nunverified\n~~~\nDone.',
                     '> why do you keep saying things like from my knowledge?\n\nI saved the rule.',
                     'See https://example.org/unverified for the list.',
                     'The knowledge base loads from the memory card.']:
            with self.subTest(text=text):
                self.assertIsNone(hook.check(dict(hook_event_name='Stop', last_assistant_message=text)))

    def test_stop_recollection_retry_transcript_and_scope(self):
        reply = 'That part is from memory.'
        path = self.root/'session.jsonl'
        path.write_text(json.dumps(dict(type='user', message=dict(content='How does it work?')))+'\n'+
                        json.dumps(dict(type='assistant', message=dict(content=[dict(type='text', text=reply)])))+'\n')
        event = dict(hook_event_name='Stop', transcript_path=str(path))
        def invoke(call):
            return subprocess.run([sys.executable,'-B',str(HOOK)], input=json.dumps(call),
                                  capture_output=True, text=True, check=True).stdout
        out = json.loads(invoke(event))
        self.assertEqual(set(out), {'decision','reason'})
        self.assertEqual(out['decision'], 'block')
        self.assertIn('("from memory")', out['reason'])
        self.assertEqual(invoke(dict(event, stop_hook_active=True)), '')
        self.assertIsNone(self.call('Write', file_path='note.md', content=reply))
        self.assertIsNone(self.call('mcp__slack__post_message', text=reply))

    def test_style_audit_and_advisory(self):
        for mode in ('--audit','--check'):
            result = subprocess.run([sys.executable,'-B',str(HOOK),mode,'-'],input=self.stock,
                                    text=True,capture_output=True,check=True)
            self.assertNotIn('community',result.stdout)
            if mode=='--audit':
                self.assertEqual(json.loads(result.stdout)['style']['tier'],'high')
            else:
                self.assertIn('Review formulaic prose',result.stdout)

    def test_registered(self):
        hooks=json.loads((HERE.parent/'settings.json').read_text())['hooks']
        for event, names in [('PreToolUse',['Write','Edit','MultiEdit','Bash','mcp__jira__add_comment','Artifact','SendUserFile']),('Stop',[''])]:
            for tool in names:
                commands=[h['command'] for row in hooks[event] if re.fullmatch(row.get('matcher','.*'),tool)
                          for h in row['hooks'] if h.get('command','').endswith('/outgoing-text.py')]
                self.assertEqual(len(commands),1,tool)


if __name__ == '__main__':
    unittest.main()
