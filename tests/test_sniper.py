import oci
import pytest

import oracle_sniper as sniper


def test_redact_patterns():
    sniper._SECRET_VALUES.clear()
    sniper.register_secret("smtp-secret-value")
    source = (
        "ocid1.user.oc1..abc 192.0.2.10 person@example.com "
        "aa:bb:cc:dd:ee:ff:00:11 -----BEGIN PRIVATE KEY-----secret"
        "-----END PRIVATE KEY----- smtp-secret-value"
    )
    result = sniper.redact(source)
    assert "ocid1." not in result
    assert "192.0.2.10" not in result
    assert "person@example.com" not in result
    assert "aa:bb:cc:dd:ee:ff:00:11" not in result
    assert "PRIVATE KEY-----secret" not in result
    assert "smtp-secret-value" not in result


@pytest.mark.parametrize("value,expected", [
    (" 2:12, 1:6 ", [(2, 12), (1, 6)]),
])
def test_parse_shape_configs_valid(value, expected):
    assert sniper.parse_shape_configs(value) == expected


@pytest.mark.parametrize("value", ["", "2-12", "two:12", "2:12,"])
def test_parse_shape_configs_invalid(value):
    with pytest.raises(sniper.FatalError):
        sniper.parse_shape_configs(value)


def test_normalize_pem():
    assert sniper.normalize_pem("one\\ntwo") == "one\ntwo"


def test_size_label():
    assert sniper.size_label("VM.Standard.A1.Flex", (2, 12)) == "2 OCPU/12 GB"
    assert sniper.size_label("VM.Standard.E4.FlexX", None) == "fixed size"


def test_load_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# full comment\nQUOTED="hello world"\nSINGLE=\'value\'\n'
        'INLINE=ap-mumbai-1   # home region\nEXISTING=file-value\nBLANK=\n'
    )
    monkeypatch.setenv("EXISTING", "already-set")
    monkeypatch.delenv("QUOTED", raising=False)
    monkeypatch.delenv("SINGLE", raising=False)
    monkeypatch.delenv("INLINE", raising=False)
    monkeypatch.delenv("BLANK", raising=False)
    sniper.load_dotenv(str(env_file))
    assert __import__("os").environ["QUOTED"] == "hello world"
    assert __import__("os").environ["SINGLE"] == "value"
    assert __import__("os").environ["INLINE"] == "ap-mumbai-1"
    assert __import__("os").environ["EXISTING"] == "already-set"


def make_error(status, code, message):
    return oci.exceptions.ServiceError(status, code, {}, message)


@pytest.mark.parametrize("error,expected", [
    (make_error(500, "InternalError", "Out of host capacity"), "capacity"),
    (make_error(429, "TooManyRequests", "slow down"), "rate"),
    (make_error(400, "LimitExceeded", "service limit"), "limit"),
    (make_error(401, "NotAuthenticated", "bad key"), "fatal"),
    (make_error(404, "NotFound", "bad OCID"), "fatal"),
    (make_error(400, "InvalidParameter", "invalid for this AD"), "retry"),
])
def test_classify(error, expected):
    assert sniper.classify(error) == expected


def test_always_free_config_accepts_supported_sizes():
    sniper.validate_always_free_config("VM.Standard.A1.Flex", [(2, 12), (1, 6), (4, 24)], 100)


@pytest.mark.parametrize("shape,configs,boot", [
    ("VM.Standard.E4.Flex", [(1, 8)], 100),
    ("VM.Standard.A1.Flex", [(5, 30)], 100),
    ("VM.Standard.A1.Flex", [(2, 16)], 100),
    ("VM.Standard.A1.Flex", [(1, 6)], 201),
    ("VM.Standard.A1.Flex", [], 100),
])
def test_always_free_config_rejects_paid_or_out_of_limit_settings(shape, configs, boot):
    with pytest.raises(sniper.FatalError):
        sniper.validate_always_free_config(shape, configs, boot)
