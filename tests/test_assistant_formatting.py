from romigrab.assistant import Assistant, normalize
from romigrab.formatting import human_bytes, human_duration, progress_bar


def test_intents_fa_en():
    a = Assistant()
    assert a.detect("سلام رمی") == "greeting"
    assert a.detect("چطور دانلود کنم؟") == "howto"
    assert a.detect("how to download a video") == "howto"
    assert a.detect("سقف حجم چقدره؟ چند گیگ؟") == "limits"
    assert a.detect("دمت گرم ممنون") == "thanks"
    assert a.detect("خطا میده دانلود نمیشه") == "error_help"
    assert a.detect("یه چیز نامربوط xyz") is None
    assert "🦊" in a.reply("سلام")


def test_normalize_arabic_letters():
    assert normalize("سلام كيفيت") == "سلام کیفیت"


def test_formatting():
    assert human_bytes(0) == "0 بایت"
    assert human_bytes(1536) == "1.5 KB"
    assert human_bytes(2 * 1024**3) == "2.0 GB"
    assert human_bytes(None) == "نامشخص"
    assert human_duration(65) == "1:05"
    assert human_duration(3661) == "1:01:01"
    assert len(progress_bar(50)) == 12
    assert progress_bar(150) == "▰" * 12
