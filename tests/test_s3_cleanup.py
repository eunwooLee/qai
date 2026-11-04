"""S3 다운로드 사본 정리 — 버킷에 라이프사이클 규칙이 없어 우리가 지운다.

    · 접두 아래에서 보관 시간(기본 24h)이 지난 것만 지우고, 새것은 남긴다
    · 접두가 비어 있으면 아무것도 안 지운다(버킷 전체 삭제 방지)
    · 보관 시간은 최소 24h, 0 이하면 끈다
    · 다중 삭제를 못 하는 구현이면 하나씩 지운다
    · 메시지 삭제 때 그 결과의 사본(xlsx·csv·json)을 지운다
    · 설정이 없거나 S3 가 터져도 예외를 올리지 않는다

실행:  python3 -m pytest tests/test_s3_cleanup.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qai_utils import s3_export as s3  # noqa: E402

NOW = 1_800_000_000.0
HOUR = 3600


class FakeS3:
    def __init__(self, objects: dict[str, float], multi: bool = True):
        self.objects = dict(objects)               # key → 올린 시각(epoch)
        self.multi = multi
        self.listed_prefix = None

    def get_paginator(self, name):
        fake = self

        class P:
            def paginate(self, Bucket, Prefix):
                fake.listed_prefix = Prefix
                keys = sorted(k for k in fake.objects if k.startswith(Prefix))
                for i in range(0, len(keys), 2):    # 페이지 나눔도 지나가게
                    yield {"Contents": [{"Key": k, "LastModified": datetime.fromtimestamp(
                        fake.objects[k], tz=timezone.utc)} for k in keys[i:i + 2]]}
        return P()

    def delete_objects(self, Bucket, Delete):
        if not self.multi:
            raise RuntimeError("NotImplemented")
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


def _setup(monkeypatch, fake, prefix="qai-exports/", keep=None):
    for k, v in {"QAI_S3_ENDPOINT": "http://s3", "QAI_S3_BUCKET": "b",
                 "QAI_S3_ACCESS_KEY": "a", "QAI_S3_SECRET_KEY": "s"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("QAI_S3_PREFIX", prefix)
    if keep is None:
        monkeypatch.delenv("QAI_S3_KEEP_HOURS", raising=False)
    else:
        monkeypatch.setenv("QAI_S3_KEEP_HOURS", keep)
    monkeypatch.setattr(s3, "_client", fake)


def test_오래된_것만_지운다(monkeypatch):
    fake = FakeS3({
        "qai-exports/old1.xlsx": NOW - 30 * HOUR,
        "qai-exports/old2.csv": NOW - 25 * HOUR,
        "qai-exports/new.xlsx": NOW - 2 * HOUR,
        "other/old.xlsx": NOW - 100 * HOUR,        # 접두 밖은 손대지 않는다
    })
    _setup(monkeypatch, fake)
    r = s3.purge_old_exports(now=NOW)
    assert r["enabled"] and r["deleted"] == 2 and r["kept"] == 1 and r["errors"] == 0
    assert set(fake.objects) == {"qai-exports/new.xlsx", "other/old.xlsx"}
    assert fake.listed_prefix == "qai-exports/"


def test_접두가_비면_안_지운다(monkeypatch):
    # 환경변수를 비우면 기본 접두로 돌아가므로, 접두를 만드는 함수가 빈 값을 줄 때를 직접 본다.
    fake = FakeS3({"a.xlsx": NOW - 100 * HOUR})
    _setup(monkeypatch, fake)
    monkeypatch.setattr(s3, "_prefix", lambda: "")
    r = s3.purge_old_exports(now=NOW)
    assert not r["enabled"] and r["reason"] == "empty-prefix"
    assert "a.xlsx" in fake.objects


def test_보관시간(monkeypatch):
    _setup(monkeypatch, FakeS3({}))
    assert s3.keep_hours() == 24
    monkeypatch.setenv("QAI_S3_KEEP_HOURS", "2")
    assert s3.keep_hours() == 24, "최소 24시간보다 짧아졌다"
    monkeypatch.setenv("QAI_S3_KEEP_HOURS", "168")
    assert s3.keep_hours() == 168
    monkeypatch.setenv("QAI_S3_KEEP_HOURS", "0")
    assert s3.keep_hours() == 0
    assert s3.purge_old_exports(now=NOW)["reason"] == "keep-hours-off"


def test_다중삭제_미지원이면_하나씩(monkeypatch):
    fake = FakeS3({"qai-exports/x.xlsx": NOW - 48 * HOUR}, multi=False)
    _setup(monkeypatch, fake)
    assert s3.purge_old_exports(now=NOW)["deleted"] == 1 and not fake.objects


def test_메시지_삭제때_사본_삭제(monkeypatch):
    fake = FakeS3({"qai-exports/r1.xlsx": NOW, "qai-exports/r1.csv": NOW,
                   "qai-exports/r2.xlsx": NOW})
    _setup(monkeypatch, fake)
    s3.delete_result_exports("r1")
    assert set(fake.objects) == {"qai-exports/r2.xlsx"}


def test_설정없거나_터져도_조용히(monkeypatch):
    for k in ("QAI_S3_ENDPOINT", "QAI_S3_BUCKET", "QAI_S3_ACCESS_KEY", "QAI_S3_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert s3.purge_old_exports(now=NOW)["reason"] == "s3-off"
    assert s3.delete_result_exports("r1") == 0

    class Boom(FakeS3):
        def get_paginator(self, name):
            raise RuntimeError("AccessDenied")
    _setup(monkeypatch, Boom({}))
    r = s3.purge_old_exports(now=NOW)
    assert r["errors"] == 1 and "AccessDenied" in r["reason"]


def test_빈_AWS_PROFILE_은_무시한다(monkeypatch):
    """운영 실측: AWS_PROFILE= (빈 값) 이면 boto3 가 ProfileNotFound 로 죽었다."""
    import types
    made = {}

    def client(*a, **kw):
        import os
        if os.environ.get("AWS_PROFILE", None) == "":
            raise RuntimeError("ProfileNotFound: The config profile () could not be found")
        made["kw"] = kw
        return FakeS3({})

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = client
    fake_cfg = types.ModuleType("botocore.config")
    fake_cfg.Config = lambda **kw: kw
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setitem(sys.modules, "botocore", types.ModuleType("botocore"))
    monkeypatch.setitem(sys.modules, "botocore.config", fake_cfg)
    _setup(monkeypatch, None)
    monkeypatch.setenv("AWS_PROFILE", "")
    monkeypatch.setenv("AWS_DEFAULT_PROFILE", "  ")
    r = s3.purge_old_exports(now=NOW)
    assert r["errors"] == 0, r
    assert "kw" in made and made["kw"]["aws_access_key_id"] == "a"
    import os
    assert "AWS_PROFILE" not in os.environ and "AWS_DEFAULT_PROFILE" not in os.environ


def test_값이_있는_프로필은_건드리지_않는다(monkeypatch):
    import os
    monkeypatch.setenv("AWS_PROFILE", "team")
    s3._drop_empty_aws_profile()
    assert os.environ["AWS_PROFILE"] == "team"
