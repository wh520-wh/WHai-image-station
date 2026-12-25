from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

# NOTE: task.params['_diagnostic'] holds a Diagnostic object (src.adapters.errors.Diagnostic)
# in live tasks, or a dict in legacy history records. Adapters and QueueManager populate it.

ProgressCallback = Callable[[float, float, str], Awaitable[None] | None]


def _normalize_ref_list(primary: str | None, items: list[str] | tuple[str, ...] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in (*(items or ()), primary or ""):
        cleaned = str(raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


@dataclass
class GenerationTask:
    id: UUID = field(default_factory=uuid4)
    platform_id: str = ""
    source_id: str = ""
    model_config_id: str = ""
    prompt: str = ""
    negative_prompt: str = ""
    params: "dict[str, Any]" = field(default_factory=dict)
    reference_image_path: str | None = None
    reference_image_paths: list[str] = field(default_factory=list)
    mask_image_path: str | None = None
    origin: str = "desktop"
    status: str = "WAITING"
    result_paths: list = field(default_factory=list)
    error: str | None = None
    created_at: datetime = field(default_factory=datetime.now)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    _completion: Future[str] = field(default_factory=Future, repr=False, compare=False)
    _progress_callback: ProgressCallback | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        refs = _normalize_ref_list(self.reference_image_path, self.reference_image_paths)
        self.reference_image_paths = refs
        self.reference_image_path = refs[0] if refs else None
        if self.mask_image_path is not None:
            cleaned_mask = str(self.mask_image_path).strip()
            self.mask_image_path = cleaned_mask or None

    def get_reference_paths(self) -> list[str]:
        return _normalize_ref_list(self.reference_image_path, self.reference_image_paths)

    def to_dict(self) -> dict:
        refs = self.get_reference_paths()
        return {
            "id": self.id,
            "task_id": str(self.id),
            "platform_id": self.platform_id,
            "source_id": self.source_id,
            "model_config_id": self.model_config_id,
            "prompt": self.prompt,
            "negative_prompt": self.negative_prompt,
            "params": deepcopy(self.params),
            "reference_image_path": refs[0] if refs else None,
            "reference_image_paths": refs,
            "mask_image_path": self.mask_image_path,
            "origin": self.origin,
            "status": self.status,
            "result_paths": list(self.result_paths),
            "error": self.error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "GenerationTask":
        raw_refs = data.get("reference_image_paths")
        refs = list(raw_refs) if isinstance(raw_refs, (list, tuple)) else []
        return cls(
            id=UUID(data["id"]) if isinstance(data["id"], str) else data["id"],
            platform_id=data.get("platform_id", ""),
            source_id=data.get("source_id", ""),
            model_config_id=data.get("model_config_id", ""),
            prompt=data.get("prompt", ""),
            negative_prompt=data.get("negative_prompt", ""),
            params=data.get("params", {}),
            reference_image_path=data.get("reference_image_path"),
            reference_image_paths=refs,
            mask_image_path=data.get("mask_image_path"),
            origin=data.get("origin", "desktop"),
            status=data.get("status", "WAITING"),
            result_paths=data.get("result_paths", []),
            error=data.get("error"),
            created_at=datetime.fromisoformat(data["created_at"]) if data.get("created_at") else datetime.now(),
            started_at=datetime.fromisoformat(data["started_at"]) if data.get("started_at") else None,
            completed_at=datetime.fromisoformat(data["completed_at"]) if data.get("completed_at") else None,
        )
