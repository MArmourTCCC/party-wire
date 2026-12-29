import tempfile
from pathlib import Path
import unittest
from case import run_case

class Bookmarks(unittest.TestCase):
    def test_two_listeners_hangup_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            a,b = Path(tmp)/"a.txt",Path(tmp)/"b.txt"
            def call(path,*answers):
                prompts=[]
                choices=iter(answers)
                def listen(prompt,words):
                    answer=next(choices,None)
                    if answer is None:
                        raise EOFError
                    self.assertIn(answer,words)
                    return answer
                try:
                    run_case(path,prompts.append,listen)
                except EOFError:
                    pass
                return prompts
            self.assertEqual(call(a,"continue","next"),["scene0","scene1"])
            self.assertEqual(call(b,"continue","next","next","singer")[-1],"solved")
            self.assertEqual(call(a,"change name"),[])
            self.assertEqual(call(a,"continue","repeat"),["scene1","scene1"])
            self.assertEqual(b.read_text(),"4")
            self.assertEqual(call(None,"continue"),["scene0"])
            self.assertEqual(call(b,"start over"),["scene0"])
            self.assertEqual(a.read_text(),"1")
