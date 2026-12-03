"""Generates the templated supply agreements and their questions (run once; output committed).

    python generate_contracts.py

Deterministic: the same table always yields the same files.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent

CONTRACTS = [
    # id, supplier, service, start, term_months, fee, pay_days, notice, sla, dpa, cap, law
    (
        "NX-2024-001",
        "Brightline Packaging Ltd",
        "packaging materials",
        "1 February 2024",
        24,
        "8,400",
        30,
        90,
        "99.5",
        "DPA-2023-07",
        "250,000",
        "Germany",
    ),
    (
        "NX-2024-002",
        "Kestrel Freight GmbH",
        "line haul transport",
        "1 March 2024",
        36,
        "61,200",
        45,
        120,
        "99.0",
        "DPA-2023-07",
        "1,000,000",
        "Germany",
    ),
    (
        "NX-2024-003",
        "Norvik IT Services AS",
        "managed network operations",
        "1 April 2024",
        12,
        "14,033",
        30,
        60,
        "99.95",
        "DPA-2024-02",
        "500,000",
        "Norway",
    ),
    (
        "NX-2024-004",
        "Solenne Cloud SAS",
        "warehouse management software hosting",
        "15 April 2024",
        36,
        "22,750",
        30,
        180,
        "99.9",
        "DPA-2024-02",
        "750,000",
        "France",
    ),
    (
        "NX-2024-005",
        "Harrow & Finch Cleaning Ltd",
        "facility cleaning",
        "1 May 2024",
        12,
        "5,900",
        14,
        30,
        "98.0",
        "DPA-2023-07",
        "100,000",
        "England and Wales",
    ),
    (
        "NX-2024-006",
        "Vantor Security BV",
        "site security services",
        "1 June 2024",
        24,
        "17,300",
        30,
        90,
        "99.0",
        "DPA-2024-02",
        "400,000",
        "the Netherlands",
    ),
    (
        "NX-2024-007",
        "Lumen Forklift Leasing GmbH",
        "electric forklift leasing",
        "1 July 2024",
        48,
        "33,600",
        30,
        150,
        "97.5",
        "DPA-2023-07",
        "300,000",
        "Germany",
    ),
    (
        "NX-2024-008",
        "Polaris Payroll Oy",
        "payroll processing",
        "1 August 2024",
        24,
        "9,150",
        20,
        90,
        "99.8",
        "DPA-2024-02",
        "600,000",
        "Finland",
    ),
    (
        "NX-2024-009",
        "Greywater Energy AB",
        "renewable electricity supply",
        "1 September 2024",
        60,
        "48,900",
        30,
        180,
        "99.0",
        "DPA-2023-07",
        "2,000,000",
        "Sweden",
    ),
    (
        "NX-2024-010",
        "Ostara Translation Services Srl",
        "document translation",
        "1 October 2024",
        12,
        "3,250",
        30,
        30,
        "99.0",
        "DPA-2024-02",
        "50,000",
        "Italy",
    ),
]

TEMPLATE = """# Supply Agreement {id}

Agreement number: {id}. Supplier: {supplier}. Service: {service}.

## Term

The agreement starts on {start} and runs for {term} months.

## Fees

The monthly fee is {fee} EUR, payable within {pay} days of invoice.

## Termination

Either party may terminate this agreement with {notice} days written notice.

## Service levels

The supplier guarantees an availability of {sla} percent per month.

## Data protection

Processing of personal data under this agreement is governed by Data Processing Addendum {dpa}.

## Liability

The supplier's total liability is capped at {cap} EUR per contract year.

## Governing law

This agreement is governed by the laws of {law}.
"""

FIELDS = [
    (
        "notice",
        "What is the termination notice period in supply agreement {id}?",
        "Either party may terminate this agreement with {notice} days written notice.",
        "{notice} days",
    ),
    (
        "fee",
        "What is the monthly fee under agreement {id}?",
        "The monthly fee is {fee} EUR, payable within {pay} days of invoice.",
        "{fee} EUR",
    ),
    (
        "sla",
        "Which availability does the supplier guarantee in contract {id}?",
        "The supplier guarantees an availability of {sla} percent per month.",
        "{sla} percent",
    ),
    (
        "cap",
        "What is the liability cap in supply agreement {id}?",
        "The supplier's total liability is capped at {cap} EUR per contract year.",
        "{cap} EUR",
    ),
    (
        "law",
        "Which country's law governs agreement {id}?",
        "This agreement is governed by the laws of {law}.",
        "{law}",
    ),
    (
        "term",
        "How long does supply agreement {id} run?",
        "The agreement starts on {start} and runs for {term} months.",
        "{term} months",
    ),
]


def main() -> None:
    questions = []
    for n, row in enumerate(CONTRACTS):
        keys = (
            "id",
            "supplier",
            "service",
            "start",
            "term",
            "fee",
            "pay",
            "notice",
            "sla",
            "dpa",
            "cap",
            "law",
        )
        values = dict(zip(keys, row, strict=True))
        slug = values["id"].lower()
        (HERE / "documents" / f"contract-{slug}.md").write_text(TEMPLATE.format(**values))
        for k in range(3):  # three different fields per contract, rotating through FIELDS
            field, question, quote, fact = FIELDS[(n + k * 2) % len(FIELDS)]
            questions.append(
                {
                    "id": f"c{n + 1:02d}-{field}",
                    "question": question.format(**values),
                    "category": "identifier",
                    "gold": [{"doc": f"contract-{slug}.md", "quote": quote.format(**values)}],
                    "key_facts": [fact.format(**values)],
                }
            )
    with (HERE / "questions.contracts.jsonl").open("w") as fh:
        for q in questions:
            fh.write(json.dumps(q) + "\n")


if __name__ == "__main__":
    main()
