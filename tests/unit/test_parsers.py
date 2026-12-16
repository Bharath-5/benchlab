from benchlab.parsers import JsonParser, MultiParser, RegexParser, Rule, XmlParser


def test_regex_multiple_metrics_per_match_and_templates():
    p = RegexParser([Rule(r"^\[(?P<scene>\w+)\] FPS: (?P<fps>[\d.]+) FrameTime: (?P<ft>[\d.]+)",
                          {"{scene} FPS": "fps", "{scene} FrameTime": "ft"})])
    assert p.parse("[build] FPS: 60 FrameTime: 16.6\n[tex] FPS: 30 FrameTime: 33.3") == {
        "build FPS": 60, "build FrameTime": 16.6, "tex FPS": 30, "tex FrameTime": 33.3}


def test_regex_ignores_non_numeric_and_normalises_whitespace():
    p = RegexParser([Rule(r"^(?P<k>.+?):\s*(?P<v>\S+)$", {"{k}  value": "v"})])
    assert p.parse("a: 1,234\nb: n/a") == {"a value": 1234.0}


def test_json_paths():
    doc = '{"results": [{"fps": 59.9}], "score": "1200", "meta": {"gpu": "x"}}'
    p = JsonParser({"FPS": "results.0.fps", "Score": "score", "GPU": "meta.gpu", "Missing": "a.b"})
    assert p.parse(doc) == {"FPS": 59.9, "Score": 1200.0}
    assert p.parse("not json") == {}


def test_xml_text_and_attributes():
    # shaped like a 3DMark exported result
    doc = """<benchmark><results><result>
               <graphicsScore>12345</graphicsScore>
               <test name="GT1" fps="61.2"/>
             </result></results></benchmark>"""
    p = XmlParser({"Graphics score": "results/result/graphicsScore",
                   "GT1 FPS": "results/result/test[@name='GT1']/@fps"})
    assert p.parse(doc) == {"Graphics score": 12345.0, "GT1 FPS": 61.2}
    assert p.parse("<broken") == {}


def test_multi_parser_merges_in_order():
    a = RegexParser([Rule(r"x=(?P<v>\d+)", {"x": "v"})])
    b = RegexParser([Rule(r"y=(?P<v>\d+)", {"y": "v"})])
    assert list(MultiParser([a, b]).parse("y=2 x=1")) == ["x", "y"]
