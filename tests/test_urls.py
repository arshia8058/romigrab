from romigrab.urls import classify_text, validate_url


def test_youtube_links():
    for url in [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://www.youtube.com/shorts/abc123XYZ",
        "https://music.youtube.com/watch?v=abc",
        "https://www.youtube.com/live/abc123",
    ]:
        info = validate_url(url)
        assert info and info.platform == "youtube", url


def test_instagram_links():
    for url in [
        "https://www.instagram.com/reel/Cabc123/",
        "https://instagram.com/p/Cabc123/",
        "https://www.instagram.com/tv/Cabc123/",
    ]:
        info = validate_url(url)
        assert info and info.platform == "instagram", url


def test_rejects_other_and_ssrf():
    for url in [
        "https://example.com/video.mp4",
        "https://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/watch?v=x",
        "https://[::1]/watch?v=x",
        "ftp://youtube.com/watch?v=x",
        "https://user:pass@www.youtube.com/watch?v=x",
        "https://youtube.com.evil.com/watch?v=x",
        "https://www.instagram.com/someuser/",
        "https://www.youtube.com/@channel",
        "javascript:alert(1)",
        "",
    ]:
        assert validate_url(url) is None, url


def test_classify_text_extracts_url():
    info = classify_text("ببین اینو https://youtu.be/abc123XYZ خیلی خوبه")
    assert info and info.platform == "youtube"
    assert classify_text("سلام خوبی؟") is None
