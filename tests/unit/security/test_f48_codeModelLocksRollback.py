# -*- coding: utf-8 -*-
"""F-48：验证码/邀请码模型全方法共享连接锁 + 异常分支 rollback + 死代码剔除。

根因：
- 两模型共用单 sqlite 连接（check_same_thread=False），但只有 verify_code/use_code
  持 `_verifyLock`/`_useLock`；create/cleanup/revoke/attempts 等写读路径无锁，
  同连接事务/游标可互相打断；
- 写路径异常分支（verification create_code、invitation use_code 等）未 rollback，
  未提交事务悬挂（后续 commit 把半截写入带下去）；
- invitation_code.use_code 在 `return self.get_code(code)` 后残留一段不可达重复代码。
"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from neurova.auth.invitation_code import InvitationCodeModel, InvitationCodeType
from neurova.auth.verification_code import VerificationCodeModel, VerificationType


def _runBlockingCheck(model, patchAttr, slowFactory, secondCall, label):
    """t1 阻塞在写路径中途；t2 的写方法若共享同一把模型锁则必须等 t1 结束。"""
    entered = threading.Event()
    release = threading.Event()
    real = getattr(model, patchAttr)

    def slow(*args, **kwargs):
        entered.set()
        release.wait(timeout=3)
        return real(*args, **kwargs)

    setattr(model, patchAttr, slow)
    done = threading.Event()

    def _t2():
        try:
            secondCall()
        finally:
            done.set()

    t1 = threading.Thread(target=slowFactory)
    t2 = threading.Thread(target=_t2)
    t1.start()
    assert entered.wait(timeout=3), f"{label}: t1 未进入写路径"
    t2.start()
    try:
        assert not done.wait(timeout=0.2), f"{label}: 第二写路径未等待模型锁（并发进入同连接）"
    finally:
        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)
    assert done.is_set()
    setattr(model, patchAttr, real)


def testVerificationModelAllConnectionPathsShareOneLock(tmp_path, monkeypatch):
    model = VerificationCodeModel(db_path=str(tmp_path / "vc.db"))
    _runBlockingCheck(
        model,
        "_delete_old_codes",
        lambda: model.create_code("lock@test.com", VerificationType.REGISTER),
        lambda: model.cleanup_expired_codes(),
        "verification",
    )


def testInvitationModelAllConnectionPathsShareOneLock(tmp_path, monkeypatch):
    model = InvitationCodeModel(db_path=str(tmp_path / "inv.db"))
    _runBlockingCheck(
        model,
        "_generate_code",
        lambda: model.create_code(code_type=InvitationCodeType.SINGLE_USE, max_uses=1),
        lambda: model.cleanup_expired_codes(),
        "invitation",
    )


def testInvitationUseCodeRollsBackOnException(tmp_path):
    model = InvitationCodeModel(db_path=str(tmp_path / "inv.db"))
    inv = model.create_code(
        code_type=InvitationCodeType.SINGLE_USE, max_uses=1, expires_in=600,
    )
    model._conn.execute(
        "CREATE TRIGGER fail_usage BEFORE INSERT ON invitation_code_usage"
        " BEGIN SELECT RAISE(ABORT, 'usage boom'); END"
    )
    model._conn.commit()

    result = model.use_code(inv.code, used_by="u1")
    assert result is None
    assert model._conn.in_transaction is False, "use_code 异常分支未 rollback（事务悬挂）"
    assert model.get_code(inv.code).current_uses == 0, "失败的 usage 仍把 current_uses 带进了库"


def testVerificationCreateCodeRollsBackOnException(tmp_path):
    model = VerificationCodeModel(db_path=str(tmp_path / "vc.db"))
    model._conn.execute(
        "CREATE TRIGGER fail_vc_insert BEFORE INSERT ON verification_codes"
        " BEGIN SELECT RAISE(ABORT, 'insert boom'); END"
    )
    model._conn.commit()

    with pytest.raises(sqlite3.IntegrityError):
        model.create_code("rollback@test.com", VerificationType.REGISTER)
    assert model._conn.in_transaction is False, "create_code 异常分支未 rollback（事务悬挂）"
