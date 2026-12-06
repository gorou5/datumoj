"""Attribution/license notice for a bundle, generated only from registry license blocks.

Pure and deterministic: no clock, no I/O. A field the registry lacks is written as
"未登记", never guessed.
"""

from __future__ import annotations

from datumoj.rikolto.core.contracts import SourceSpec

NOTICE_NAME = "NOTICE.md"
UNREGISTERED = "未登记"


def build_notice(registry, source_ids) -> bytes:
    """Return NOTICE.md bytes: one section per distinct source id, sorted by id."""
    lines = ["# 署名与许可通知", "", "本包使用了下列来源的数据；署名、许可与条款取自来源注册表。", ""]
    for source_id in sorted(set(source_ids)):
        spec = registry.get(source_id)
        license_info = None
        if spec is not None:
            spec = SourceSpec.model_validate(spec.model_dump())
            license_info = spec.license if spec.id == source_id else None
        lines.append(f"## {source_id}")
        lines.append("")
        for label, value in (("署名", getattr(license_info, "attribution", None)),
                             ("许可", getattr(license_info, "name", None)),
                             ("链接", getattr(license_info, "url", None))):
            lines.append(f"- {label}：{(value or '').strip() or UNREGISTERED}")
        notes = (getattr(license_info, "notes", None) or "").strip()
        if notes:
            lines.append(f"- 条款：{notes}")
        lines.append("")
    return "\n".join(lines).encode("utf-8")
