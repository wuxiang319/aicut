from aicut_agent.commentary import theme


def test_theme_marker_shows_old_and_new_line():
    ln = theme.Line(id="L007", text="莉娜整个人沉进泥潭里藏身", type="fact")
    ln.review["proofread"] = {"before": "艾莉彻底没入泥潭窒息溺亡", "problem": "她没有死",
                              "evidence": "76:53 [画面 V159] 仍露出脑袋", "kind": "死亡"}
    marks = theme._markers([(ln, 100, 50)], 25.0)
    assert len(marks) == 1
    text = marks[0]["text"]
    assert text.startswith("AI审查·校对｜L007") and "艾莉彻底没入泥潭窒息溺亡 → 莉娜整个人沉进泥潭里藏身" in text
    assert marks[0]["start"] == 100 and marks[0]["end"] == 149


def test_summary_line_of_the_read_through():
    assert theme._proof_line({}) == ""
    assert "改写 2 句" in theme._proof_line({"checked": 80, "found": 3, "fixed": 2})
    assert "未完成" in theme._proof_line({"error": "timeout"})
