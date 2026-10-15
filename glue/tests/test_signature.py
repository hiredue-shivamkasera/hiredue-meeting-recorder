import base64

from recorder_glue import signature

SECRET = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()


def test_valid_signature_round_trips():
    payload = {"b": 1, "a": {"z": [1, 2], "y": "x"}}
    assert signature.verify(SECRET, payload, signature.sign(SECRET, payload))


def test_key_order_does_not_matter():
    a = {"x": 1, "y": 2}
    b = {"y": 2, "x": 1}
    assert signature.sign(SECRET, a) == signature.sign(SECRET, b)


def test_tampered_payload_is_rejected():
    payload = {"bot_id": "bot_1", "trigger": "bot.state_change"}
    sig = signature.sign(SECRET, payload)
    payload["bot_id"] = "bot_2"
    assert not signature.verify(SECRET, payload, sig)


def test_missing_header_is_rejected():
    assert not signature.verify(SECRET, {"a": 1}, None)
    assert not signature.verify(SECRET, {"a": 1}, "")
