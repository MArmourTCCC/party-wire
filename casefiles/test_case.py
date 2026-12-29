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


class ExpandedTests(unittest.TestCase):
    def test_catalogue(self):
        for key, (_, _, _, _, number, titles) in case.SHOWS.items():
            rows = [f'<item><title>S{number} E{n}: {title}</title><enclosure url="https://example.org/{n}"/></item>'
                    for n,title in enumerate(titles,1)]
            def feed(rows):
                return "<rss><channel>"+''.join(rows)+"</channel></rss>"
            self.assertEqual(list(season(feed(reversed(rows)),key)),list(range(1,len(rows)+1)))
            for bad in (rows[1:], rows+rows[:1]):
                with self.assertRaises(ValueError):
                    season(feed(bad),key)

    def test_profile_per_show(self):
        with tempfile.TemporaryDirectory() as d, patch.object(case,"ROOT",Path(d)), patch.object(case,"STATE",Path(d)):
            media = Path(d)/"media"
            media.mkdir()
            old = Path(d)/"matt-ben2.json"
            old.write_text("[3, 400000]")
            for key, (_, prefix, *_) in case.SHOWS.items():
                n = 3 if key == "one" else 1
                (media/f"{prefix}-{n}.ulaw").write_bytes(bytes(800000))
                path = case.bookmark("matt",key)
                with patch.object(case,"stream",side_effect=EOFError) as stream:
                    with self.assertRaises(EOFError):
                        case.listen_season(path,lambda _:None,lambda *_:"continue",
                                           clock=iter([0,20]).__next__,key=key)
                    stream.assert_called_once_with(n,320000 if key=="one" else 0,prefix)
                self.assertIsNone(case.bookmark("guest",key))
                self.assertFalse(case.bookmark("eleanor",key).exists())
            self.assertEqual(json.loads(old.read_text()),[3,480000])
            self.assertEqual(len(list(Path(d).glob("matt-*.json"))),3)

    def test_stateless_playback(self):
        import guard
        for kind, field in [("story","STORY"),("podcast","PODCAST_EPISODE"),("joke","JOKE")]:
            for number in (1,2):
                clip = f"partywire/{kind}/{number}"
                def respond(command):
                    if command == "GET VARIABLE PARTYWIRE_"+field:
                        return f"200 result=1 ({clip})"
                    return "200 result=0"
                with patch.object(case,"agi",side_effect=respond) as agi, patch.object(case,"bookmark") as bookmark:
                    guard.playback(kind)
                    agi.assert_called_with(f'STREAM FILE {clip} ""')
                    bookmark.assert_not_called()

    def test_dialplan(self):
        import routes
        source = (Path(__file__).resolve().parents[1]/"asterisk/extensions_partywire.conf").read_text()
        updated = routes.transform(source)
        self.assertEqual(updated.count("EAGI(/opt/partywire/casefiles/guard,"),4)
        self.assertIn("n(playback),EAGI",updated)
        self.assertEqual(routes.transform(updated),updated)
        self.assertEqual(routes.transform(updated,True),source)
        with self.assertRaises(ValueError):
            routes.transform(source.replace("Playback(partywire/weather)", "NoOp()"))

    def test_previous_routes(self):
        import routes
        source = (Path(__file__).resolve().parents[1]/"asterisk/extensions_partywire.conf").read_text()
        expected = routes.transform(source)
        previous = expected.replace("/casefiles/guard", "/pilot/guard")
        block = "; BEGIN CASE PILOT\n; END CASE PILOT\n"
        self.assertEqual(routes.transform(previous + block),
                         expected + block.replace("PILOT", "FILES"))
