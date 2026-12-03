"""Evaluation dataset loading and validation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "single_hop",
    "identifier",
    "table_numeric",
    "multi_doc",
    "conflict",
    "relationship",
    "unanswerable",
]
DEV_FRACTION = 40  # percent


class GoldEvidence(BaseModel):
    doc: str
    quote: str = Field(min_length=1)


class Question(BaseModel):
    id: str
    question: str = Field(min_length=1)
    category: Category
    gold: list[GoldEvidence]
    key_facts: list[str] = Field(default_factory=list)

    @property
    def answerable(self) -> bool:
        return self.category != "unanswerable"

    @property
    def split(self) -> Literal["dev", "test"]:
        return split_of(self.id)


def split_of(question_id: str) -> Literal["dev", "test"]:
    """Deterministic split from the id, so nobody chooses which questions are 'easy'."""
    bucket = int(hashlib.sha256(question_id.encode()).hexdigest(), 16) % 100
    return "dev" if bucket < DEV_FRACTION else "test"


def rendered_name(source: str) -> str:
    """Name of the file that is uploaded for a source file."""
    for suffix, replacement in ((".docx.md", ".docx"), (".pdf.md", ".pdf"), (".scan.txt", ".pdf")):
        if source.endswith(suffix):
            return source[: -len(suffix)] + replacement
    return source


@dataclass(frozen=True)
class Dataset:
    name: str
    version: str
    root: Path
    questions: list[Question]
    sources: list[Path]
    content_hash: str

    def select(self, split: str) -> list[Question]:
        if split == "all":
            return list(self.questions)
        return [q for q in self.questions if q.split == split]


class DatasetError(ValueError):
    pass


def load_dataset(root: Path) -> Dataset:
    sources = sorted(p for p in (root / "documents").iterdir() if p.is_file())
    if not sources:
        raise DatasetError(f"no documents in {root / 'documents'}")
    names = {rendered_name(p.name) for p in sources}
    if len(names) != len(sources):
        raise DatasetError("two sources render to the same file name")

    questions: list[Question] = []
    question_files = sorted(root.glob("questions*.jsonl"))
    for path in question_files:
        for line_number, line in enumerate(path.read_text().splitlines(), start=1):
            if line.strip():
                try:
                    questions.append(Question.model_validate_json(line))
                except ValueError as exc:
                    raise DatasetError(f"{path.name}:{line_number}: {exc}") from exc

    seen: set[str] = set()
    for q in questions:
        if q.id in seen:
            raise DatasetError(f"duplicate question id {q.id}")
        seen.add(q.id)
        if q.answerable != bool(q.gold):
            raise DatasetError(
                f"{q.id}: answerable questions need gold evidence, unanswerable ones none"
            )
        for g in q.gold:
            if g.doc not in names:
                raise DatasetError(f"{q.id}: unknown document {g.doc}")

    digest = hashlib.sha256()
    for path in [*sources, *question_files]:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    meta = (
        json.loads((root / "dataset.json").read_text()) if (root / "dataset.json").exists() else {}
    )
    return Dataset(
        name=meta.get("name", root.parent.name),
        version=meta.get("version", root.name),
        root=root,
        questions=sorted(questions, key=lambda q: q.id),
        sources=sources,
        content_hash=digest.hexdigest()[:16],
    )
