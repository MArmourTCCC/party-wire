import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import case
from episodes import TITLES, season

class PodcastTests(unittest.TestCase):
    def test_newest_first_and_incomplete_feeds(self):
        rows = [f'<item><title>S2 E{n}: {title}</title><enclosure url="https://example.org/{n}"/></item>'
                for n,title in enumerate(TITLES,1)]
        def feed(items):
            return "<rss><channel><item><title>Trailer</title></item>"+''.join(items)+"</channel></rss>"
        self.assertEqual(list(season(feed(reversed(rows)))), list(range(1,9)))
        with self.assertRaises(ValueError):
            season(feed(rows[1:]))

    def test_hangup_switch_resume_and_completion(self):
        with tempfile.TemporaryDirectory() as d, patch.object(case,"ROOT",Path(d)):
            media = Path(d)/"media"
            media.mkdir()
            for i in range(1,9):
                with (media/f"ben-s2-{i}.ulaw").open("wb") as f:
                    f.truncate(8000*900)
            a,b = Path(d)/"a.json", Path(d)/"b.json"
            def call(path, answers, cutoff=None):
                heard=[]
                def listen(prompt,words):
                    if not answers:
                        raise EOFError
                    answer = answers.pop(0)
                    self.assertIn(answer,words)
                    return answer
                def play(n,offset):
                    heard.append((n,offset))
                    if n == cutoff:
                        raise SystemExit
                try:
                    case.listen_season(path,lambda _:None,listen,play,iter([0,45]).__next__ if cutoff else lambda:0)
                except (SystemExit, EOFError):
                    pass
                return heard
            self.assertEqual(call(a,["continue"],1),[(1,0)])
            self.assertEqual(call(b,["continue"]),[(1,0)])
            self.assertEqual(call(a,["change name"]),[])
            self.assertEqual(call(a,["continue"]),[(1,35*8000)])
            self.assertEqual(call(b,["continue"]+["next"]*6),[(i,0) for i in range(2,9)])
            self.assertEqual(json.loads(b.read_text()),[9,0])
            self.assertEqual(json.loads(a.read_text()),[2,0])
            self.assertEqual(call(None,["continue"]),[(1,0)])
            self.assertEqual(call(b,["start over"]),[(1,0)])
            (media/"ben-s2-2.ulaw").unlink()
            self.assertEqual(call(a,["continue"]),[])
            self.assertEqual(json.loads(a.read_text()),[2,0])


class DisconnectTests(unittest.TestCase):
    def test_cadence(self):
        import math
        from array import array

        def burst(hz):
            return array("h", (int(3000 * math.sin(math.tau * hz * i / 8000))
                               for i in range(2040)))

        low, high = burst(345), burst(444)
        dual = array("h", (a+b for a,b in zip(low, high))).tobytes()
        pause = bytes(len(dual))
        for audio in (dual*10, (low.tobytes()+pause)*6,
                      (dual+pause*2)*6, (dual+pause)*3, pause*10):
            self.assertFalse(case.Disconnect().feed(audio))
        audio = (dual+pause)*4
        detector = case.Disconnect()
        self.assertTrue(any(detector.feed(audio[i:i+317])
                            for i in range(0, len(audio), 317)))
