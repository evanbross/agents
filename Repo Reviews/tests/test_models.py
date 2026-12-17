# =============================================================================
# Copyright (c) 2026 ZombieTech LLC. All rights reserved.
#
# SPDX-License-Identifier: PolyForm-Strict-1.0.0
# See LICENSE in the project root for the full terms.
#
# Licensing inquiries: license@zombietech.biz
# =============================================================================
import pytest
from pydantic import ValidationError

from repo_reviews.models import CriticReport, TriageReport


def test_critic_report_rejects_unknown_severity() -> None:
    raw = '{"findings":[{"severity":"urgent","file":"a.py","line":1,"issue":"x","rationale":"y"}]}'
    with pytest.raises(ValidationError):
        CriticReport.model_validate_json(raw)


def test_triage_report_roundtrip() -> None:
    raw = (
        '{"triaged":[{"finding":{"severity":"high","file":"a.py","line":3,"issue":"i","rationale":"r"},'
        '"verdict":"confirmed","evidence":"e","suggested_fix":"f"}]}'
    )
    assert TriageReport.model_validate_json(raw).triaged[0].verdict == "confirmed"
