"""Hand-written questions with gold evidence quotes (run once; output committed).

Every quote is checked to occur verbatim in its source document before writing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).parent
DOCS = HERE / "documents"
SOURCE_FOR = {  # rendered file name -> source file name
    "employee-handbook.docx": "employee-handbook.docx.md",
    "it-acceptable-use.docx": "it-acceptable-use.docx.md",
    "board-minutes-2024-q3.pdf": "board-minutes-2024-q3.pdf.md",
    "routeplanner-spec.pdf": "routeplanner-spec.pdf.md",
    "annual-report-summary-2023.pdf": "annual-report-summary-2023.pdf.md",
    "invoice-2024-0457.pdf": "invoice-2024-0457.scan.txt",
    "invoice-2024-0613.pdf": "invoice-2024-0613.scan.txt",
    "invoice-2024-0788.pdf": "invoice-2024-0788.scan.txt",
}


def g(doc: str, quote: str) -> dict[str, str]:
    return {"doc": doc, "quote": quote}


Q: list[tuple[str, str, str, list[dict[str, str]], list[str]]] = [
    # (id, category, question, gold, key_facts)
    # --- single hop: policies ------------------------------------------------------------
    (
        "t01",
        "single_hop",
        "What is the hotel limit per night in London?",
        [g("travel-policy.md", "In London, Paris and New York the limit is 220 EUR per night.")],
        ["220 EUR"],
    ),
    (
        "t02",
        "single_hop",
        "How much can I spend on a hotel per night in most cities?",
        [g("travel-policy.md", "The nightly hotel limit is 150 EUR in most cities.")],
        ["150 EUR"],
    ),
    (
        "t03",
        "single_hop",
        "Can I fly business class on a four hour flight?",
        [g("travel-policy.md", "Economy class is mandatory for flights under six hours.")],
        ["economy"],
    ),
    (
        "t04",
        "single_hop",
        "Which trips need my manager's approval before booking?",
        [
            g(
                "travel-policy.md",
                "Trips with an estimated total cost above 2,000 EUR require written approval from the employee's line manager before booking.",
            )
        ],
        ["2,000 EUR"],
    ),
    (
        "t05",
        "single_hop",
        "What is the daily meal allowance on international trips?",
        [g("travel-policy.md", "For international trips the daily allowance is 60 EUR.")],
        ["60 EUR"],
    ),
    (
        "t06",
        "single_hop",
        "Where do I book business travel?",
        [g("travel-policy.md", "All business trips must be booked through the TravelDesk portal.")],
        ["TravelDesk"],
    ),
    (
        "t07",
        "single_hop",
        "When should I take the train instead of flying?",
        [
            g(
                "travel-policy.md",
                "Rail travel is preferred over flying for journeys that take less than four hours by train.",
            )
        ],
        ["four hours"],
    ),
    (
        "e01",
        "single_hop",
        "Above which amount do I need an itemised receipt?",
        [g("expense-policy.md", "An itemised receipt is required for every expense above 25 EUR.")],
        ["25 EUR"],
    ),
    (
        "e02",
        "single_hop",
        "How long do I have to submit an expense claim?",
        [
            g(
                "expense-policy.md",
                "Expenses must be submitted in the ExpenseHub tool within 30 days of the date they were incurred.",
            )
        ],
        ["30 days"],
    ),
    (
        "e03",
        "single_hop",
        "Can I get reimbursed for wine at a business dinner?",
        [g("expense-policy.md", "Alcoholic drinks are not reimbursable under any circumstances.")],
        ["not reimbursable"],
    ),
    (
        "e04",
        "single_hop",
        "How quickly are approved expenses paid back?",
        [g("expense-policy.md", "Approved expenses are reimbursed within 10 business days.")],
        ["10 business days"],
    ),
    (
        "e05",
        "table_numeric",
        "Who approves client entertainment expenses?",
        [g("expense-policy.md", "| Client entertainment | Department head |")],
        ["Department head"],
    ),
    (
        "s01",
        "single_hop",
        "What is the minimum password length?",
        [g("information-security-policy.md", "Passwords must be at least 14 characters long.")],
        ["14 characters"],
    ),
    (
        "s02",
        "single_hop",
        "Is multi-factor authentication required for the VPN?",
        [
            g(
                "information-security-policy.md",
                "Multi-factor authentication is mandatory for email, VPN and all cloud applications.",
            )
        ],
        ["mandatory"],
    ),
    (
        "s03",
        "single_hop",
        "Can I copy company files to a USB stick?",
        [
            g(
                "information-security-policy.md",
                "Storing company data on USB storage devices is prohibited.",
            )
        ],
        ["prohibited"],
    ),
    (
        "s04",
        "single_hop",
        "Within how many hours must a suspected security incident be reported?",
        [
            g(
                "information-security-policy.md",
                "Suspected security incidents must be reported to security@tallis.example within 24 hours of discovery.",
            )
        ],
        ["24 hours"],
    ),
    (
        "s05",
        "single_hop",
        "What are the information classification levels?",
        [
            g(
                "information-security-policy.md",
                "Information is classified into four levels: Public, Internal, Confidential and Restricted.",
            )
        ],
        ["Restricted"],
    ),
    (
        "s06",
        "single_hop",
        "Which disk encryption must laptops use?",
        [
            g(
                "information-security-policy.md",
                "All company laptops must use full-disk encryption with BitLocker or FileVault.",
            )
        ],
        ["BitLocker"],
    ),
    (
        "i01",
        "single_hop",
        "How fast must we start responding to a SEV1 incident?",
        [
            g(
                "incident-response-plan.md",
                "SEV1 means a complete outage of a customer-facing system; the response must start within 15 minutes.",
            )
        ],
        ["15 minutes"],
    ),
    (
        "i02",
        "single_hop",
        "When is a postmortem due after a major incident?",
        [
            g(
                "incident-response-plan.md",
                "A blameless postmortem must be published within 5 business days after a SEV1 or SEV2 incident is resolved.",
            )
        ],
        ["5 business days"],
    ),
    (
        "i03",
        "single_hop",
        "Who owns external communication during a SEV2 incident?",
        [
            g(
                "incident-response-plan.md",
                "Every SEV1 and SEV2 incident has an incident commander who coordinates the response and owns external communication.",
            )
        ],
        ["incident commander"],
    ),
    (
        "p01",
        "single_hop",
        "How many quotes do I need for a 12,000 EUR purchase?",
        [
            g(
                "procurement-policy.md",
                "At least three written quotes are required for any purchase above 10,000 EUR.",
            )
        ],
        ["three"],
    ),
    (
        "p02",
        "single_hop",
        "Who approves a purchase of 30,000 EUR?",
        [
            g(
                "procurement-policy.md",
                "Purchases from 5,000 EUR up to 50,000 EUR are approved by the department head.",
            )
        ],
        ["department head"],
    ),
    (
        "p03",
        "single_hop",
        "Who must approve purchases above 50,000 EUR?",
        [
            g(
                "procurement-policy.md",
                "Purchases above 50,000 EUR require approval by the Chief Financial Officer.",
            )
        ],
        ["Chief Financial Officer"],
    ),
    (
        "o01",
        "single_hop",
        "When do new hires receive their laptop?",
        [
            g(
                "onboarding-guide.md",
                "New employees receive their laptop by courier three working days before their start date.",
            )
        ],
        ["three working days"],
    ),
    (
        "o02",
        "single_hop",
        "How long is the probation period?",
        [g("onboarding-guide.md", "The probation period is six months.")],
        ["six months"],
    ),
    (
        "o03",
        "single_hop",
        "By when must security awareness training be completed?",
        [
            g(
                "onboarding-guide.md",
                "Security awareness training must be completed within the first week.",
            )
        ],
        ["first week"],
    ),
    (
        "k01",
        "single_hop",
        "What is the maximum value of gifts I may accept from a business partner?",
        [
            g(
                "code-of-conduct.md",
                "Employees may accept gifts with a value of up to 50 EUR per year from any single business partner.",
            )
        ],
        ["50 EUR"],
    ),
    (
        "k02",
        "single_hop",
        "How can I report a concern anonymously?",
        [
            g(
                "code-of-conduct.md",
                "Concerns can be reported anonymously through the Integrity Line, which is operated by an independent provider and available 24 hours a day.",
            )
        ],
        ["Integrity Line"],
    ),
    (
        "v01",
        "single_hop",
        "How quickly are data access requests answered?",
        [
            g(
                "privacy-notice.md",
                "Requests to access, correct or delete personal data are answered within 30 days of receipt.",
            )
        ],
        ["30 days"],
    ),
    (
        "v02",
        "single_hop",
        "How do I contact the Data Protection Officer?",
        [
            g(
                "privacy-notice.md",
                "The Data Protection Officer can be reached at privacy@tallis.example.",
            )
        ],
        ["privacy@tallis.example"],
    ),
    (
        "w01",
        "single_hop",
        "When is the vendor hotline open?",
        [
            g(
                "vendor-notes.md",
                "The facilities vendor hotline is available on weekdays from 07:00 to 19:00.",
            )
        ],
        ["07:00 to 19:00"],
    ),
    (
        "w02",
        "single_hop",
        "How much is the home office allowance?",
        [
            g(
                "remote-work-policy-2024.md",
                "A home office allowance of 300 EUR is paid once per calendar year with the March payroll.",
            )
        ],
        ["300 EUR"],
    ),
    (
        "w03",
        "single_hop",
        "How many days per year can I work from another EU country?",
        [
            g(
                "remote-work-policy-2024.md",
                "Employees may work from another EU country for up to 20 working days per calendar year after notifying HR.",
            )
        ],
        ["20 working days"],
    ),
    (
        "w04",
        "single_hop",
        "What are the core hours when working remotely?",
        [
            g(
                "remote-work-policy-2024.md",
                "Core hours are 10:00 to 15:00 local time, during which employees must be reachable.",
            ),
            g(
                "remote-work-policy-2022.md",
                "Core hours are 10:00 to 15:00 local time, during which employees must be reachable.",
            ),
        ],
        ["10:00 to 15:00"],
    ),
    # --- single hop: DOCX -----------------------------------------------------------------
    (
        "h01",
        "single_hop",
        "How many days of annual leave do full-time employees get?",
        [
            g(
                "employee-handbook.docx",
                "Full-time employees receive 28 days of paid annual leave per calendar year.",
            )
        ],
        ["28 days"],
    ),
    (
        "h02",
        "single_hop",
        "Until when can carried-over leave days be used?",
        [
            g(
                "employee-handbook.docx",
                "Up to 5 unused leave days can be carried over and must be taken by 31 March of the following year.",
            )
        ],
        ["31 March"],
    ),
    (
        "h03",
        "single_hop",
        "From which day of sickness do I need a medical certificate?",
        [
            g(
                "employee-handbook.docx",
                "A medical certificate is required from the fourth calendar day of sickness.",
            )
        ],
        ["fourth"],
    ),
    (
        "h04",
        "single_hop",
        "How is overtime compensated?",
        [
            g(
                "employee-handbook.docx",
                "Overtime must be approved in advance and is compensated with time off in lieu.",
            )
        ],
        ["time off in lieu"],
    ),
    (
        "h05",
        "single_hop",
        "Does the company top up parental pay?",
        [
            g(
                "employee-handbook.docx",
                "Tallis Group tops up statutory parental pay to 80 percent of salary for up to 12 weeks.",
            )
        ],
        ["80 percent"],
    ),
    (
        "u01",
        "single_hop",
        "How do I install new software on my laptop?",
        [
            g(
                "it-acceptable-use.docx",
                "Software may only be installed through the AppHub self-service portal.",
            )
        ],
        ["AppHub"],
    ),
    (
        "u02",
        "single_hop",
        "Who can access network monitoring data?",
        [g("it-acceptable-use.docx", "Monitoring data is accessed only by the security team.")],
        ["security team"],
    ),
    # --- single hop: PDF -----------------------------------------------------------------
    (
        "b01",
        "single_hop",
        "How much did the board approve for warehouse automation?",
        [
            g(
                "board-minutes-2024-q3.pdf",
                "The Board approved a capital budget of 4.2 million EUR for the warehouse automation programme at the Hamburg and Rotterdam sites.",
            )
        ],
        ["4.2 million EUR"],
    ),
    (
        "b02",
        "single_hop",
        "Who was appointed Chief Financial Officer?",
        [
            g(
                "board-minutes-2024-q3.pdf",
                "The Board appointed Maria Lindqvist as Chief Financial Officer, effective 1 October 2024.",
            )
        ],
        ["Maria Lindqvist"],
    ),
    (
        "b03",
        "single_hop",
        "What dividend per share did the board propose?",
        [
            g(
                "board-minutes-2024-q3.pdf",
                "The Board resolved to propose a dividend of 0.85 EUR per share to the annual general meeting.",
            )
        ],
        ["0.85 EUR"],
    ),
    (
        "r01",
        "single_hop",
        "What is the maximum number of stops per route in RoutePlanner?",
        [g("routeplanner-spec.pdf", "A single route can contain at most 500 stops.")],
        ["500 stops"],
    ),
    (
        "r02",
        "single_hop",
        "What is the RoutePlanner API rate limit?",
        [
            g(
                "routeplanner-spec.pdf",
                "The public API allows 100 requests per minute per customer account.",
            )
        ],
        ["100 requests per minute"],
    ),
    (
        "r03",
        "single_hop",
        "What availability is RoutePlanner v3 offered with?",
        [
            g(
                "routeplanner-spec.pdf",
                "RoutePlanner v3 is offered with an availability target of 99.9 percent per calendar month.",
            )
        ],
        ["99.9 percent"],
    ),
    (
        "r04",
        "single_hop",
        "In which regions is RoutePlanner hosted?",
        [
            g(
                "routeplanner-spec.pdf",
                "RoutePlanner v3 is hosted in the EU (Frankfurt) and in the UK (London) regions.",
            )
        ],
        ["Frankfurt"],
    ),
    (
        "a01",
        "table_numeric",
        "What was group revenue in 2023?",
        [
            g(
                "annual-report-summary-2023.pdf",
                "Group revenue reached 182 million EUR in 2023, an increase of 9 percent over 2022.",
            )
        ],
        ["182 million EUR"],
    ),
    (
        "a02",
        "table_numeric",
        "How many people did Tallis Group employ at the end of 2023?",
        [
            g(
                "annual-report-summary-2023.pdf",
                "At the end of 2023 Tallis Group employed 1,240 people and operated 14 warehouses in six countries.",
            )
        ],
        ["1,240"],
    ),
    (
        "a03",
        "table_numeric",
        "By how much did CO2 emissions fall in 2023?",
        [
            g(
                "annual-report-summary-2023.pdf",
                "Scope 1 and 2 CO2 emissions decreased by 12 percent compared with 2022, mainly through the switch to electric forklifts.",
            )
        ],
        ["12 percent"],
    ),
    (
        "a04",
        "table_numeric",
        "What was the operating profit in 2023?",
        [g("annual-report-summary-2023.pdf", "Operating profit was 14.6 million EUR.")],
        ["14.6 million EUR"],
    ),
    # --- identifier: scanned invoices, CSV, codes --------------------------------------------
    (
        "n01",
        "identifier",
        "What is the total amount due on invoice INV-2024-0457?",
        [g("invoice-2024-0457.pdf", "Total amount due: 18,940.00 EUR")],
        ["18,940.00 EUR"],
    ),
    (
        "n02",
        "identifier",
        "When is payment due for invoice INV-2024-0613?",
        [g("invoice-2024-0613.pdf", "Payment due date: 2 October 2024")],
        ["2 October 2024"],
    ),
    (
        "n03",
        "identifier",
        "Which company issued invoice INV-2024-0788?",
        [g("invoice-2024-0788.pdf", "NORVIK IT SERVICES AS")],
        ["Norvik"],
    ),
    (
        "n04",
        "identifier",
        "What service was billed on INV-2024-0613?",
        [g("invoice-2024-0613.pdf", "Service: line haul Hamburg to Rotterdam")],
        ["line haul"],
    ),
    (
        "x01",
        "identifier",
        "What is the price of SKU PAL-IND-120?",
        [
            g(
                "pallet-price-list.csv",
                "sku: PAL-IND-120; description: Industrial pallet 120x100 cm; unit: piece; price_eur: 18.20",
            )
        ],
        ["18.20"],
    ),
    (
        "x02",
        "identifier",
        "How much does a roll of WRAP-23 cost?",
        [
            g(
                "pallet-price-list.csv",
                "sku: WRAP-23; description: Stretch wrap 23 micron; unit: roll; price_eur: 21.40",
            )
        ],
        ["21.40"],
    ),
    (
        "x03",
        "identifier",
        "Who manages warehouse site WH-WAW-02?",
        [
            g(
                "warehouse-sites.csv",
                "site_code: WH-WAW-02; city: Warsaw; country: Poland; capacity_pallets: 21000; site_manager: Piotr Nowak",
            )
        ],
        ["Piotr Nowak"],
    ),
    (
        "x04",
        "identifier",
        "What is the pallet capacity of WH-LYS-01?",
        [
            g(
                "warehouse-sites.csv",
                "site_code: WH-LYS-01; city: Lyon; country: France; capacity_pallets: 17500; site_manager: Claire Martin",
            )
        ],
        ["17500"],
    ),
    (
        "x05",
        "identifier",
        "What does a SEV3 incident mean?",
        [
            g(
                "incident-response-plan.md",
                "SEV3 means a minor issue with a workaround; the response must start within 1 business day.",
            )
        ],
        ["workaround"],
    ),
    (
        "x06",
        "identifier",
        "What does DPA-2024-02 say about engaging subprocessors?",
        [
            g(
                "dpa-2024-02.md",
                "Subprocessors may only be engaged with 60 days prior written notice to Tallis Group.",
            )
        ],
        ["60 days"],
    ),
    # --- table / numeric -------------------------------------------------------------------
    (
        "d01",
        "table_numeric",
        "How long are supplier invoices retained?",
        [g("data-retention-policy.md", "| Supplier invoices | 10 years |")],
        ["10 years"],
    ),
    (
        "d02",
        "table_numeric",
        "How long do we keep CVs of rejected applicants?",
        [g("data-retention-policy.md", "| CVs of rejected applicants | 6 months |")],
        ["6 months"],
    ),
    (
        "d03",
        "table_numeric",
        "What is the retention period for CCTV recordings?",
        [g("data-retention-policy.md", "| CCTV recordings | 72 hours |")],
        ["72 hours"],
    ),
    (
        "d04",
        "table_numeric",
        "How long are HR files kept after someone leaves?",
        [
            g(
                "data-retention-policy.md",
                "| Employee HR files | 6 years after the employee leaves |",
            )
        ],
        ["6 years"],
    ),
    (
        "d05",
        "table_numeric",
        "Which warehouse site has the largest capacity?",
        [
            g(
                "warehouse-sites.csv",
                "site_code: WH-HAM-01; city: Hamburg; country: Germany; capacity_pallets: 42000; site_manager: Jonas Weber",
            )
        ],
        ["Hamburg"],
    ),
    # --- multi-document ---------------------------------------------------------------------
    (
        "m01",
        "multi_doc",
        "Which is retained longer: business email or supplier invoices?",
        [
            g("data-retention-policy.md", "| Supplier invoices | 10 years |"),
            g("data-retention-policy.md", "| Business email | 3 years |"),
        ],
        ["10 years", "3 years"],
    ),
    (
        "m02",
        "multi_doc",
        "The board approved automation at two sites; who manages those warehouses?",
        [
            g(
                "board-minutes-2024-q3.pdf",
                "The Board approved a capital budget of 4.2 million EUR for the warehouse automation programme at the Hamburg and Rotterdam sites.",
            ),
            g(
                "warehouse-sites.csv",
                "site_code: WH-HAM-01; city: Hamburg; country: Germany; capacity_pallets: 42000; site_manager: Jonas Weber",
            ),
            g(
                "warehouse-sites.csv",
                "site_code: WH-RTM-01; city: Rotterdam; country: Netherlands; capacity_pallets: 38000; site_manager: Eva de Vries",
            ),
        ],
        ["Jonas Weber", "Eva de Vries"],
    ),
    (
        "m03",
        "multi_doc",
        "If a SEV2 incident involves a security breach, how fast must it be reported to security and how fast must the response start?",
        [
            g(
                "information-security-policy.md",
                "Suspected security incidents must be reported to security@tallis.example within 24 hours of discovery.",
            ),
            g(
                "incident-response-plan.md",
                "SEV2 means a major degradation; the response must start within 1 hour.",
            ),
        ],
        ["24 hours", "1 hour"],
    ),
    (
        "m04",
        "multi_doc",
        "I am a new hire still on probation: can I work remotely?",
        [
            g(
                "remote-work-policy-2024.md",
                "Employees who have completed their probation period may work remotely.",
            ),
            g("onboarding-guide.md", "The probation period is six months."),
        ],
        ["six months"],
    ),
    (
        "m05",
        "multi_doc",
        "Who approves a 40,000 EUR purchase and how many quotes are needed?",
        [
            g(
                "procurement-policy.md",
                "Purchases from 5,000 EUR up to 50,000 EUR are approved by the department head.",
            ),
            g(
                "procurement-policy.md",
                "At least three written quotes are required for any purchase above 10,000 EUR.",
            ),
        ],
        ["department head", "three"],
    ),
    # --- conflicting sources -----------------------------------------------------------------
    (
        "f01",
        "conflict",
        "How many days per week can employees work remotely?",
        [
            g("remote-work-policy-2024.md", "Employees may work remotely up to 3 days per week."),
            g("remote-work-policy-2022.md", "Employees may work remotely up to 2 days per week."),
        ],
        ["3 days"],
    ),
    (
        "f02",
        "conflict",
        "What is the mileage rate for using my private car on business?",
        [
            g(
                "expense-policy-update-2024.md",
                "The mileage rate for business use of a private car increases to 0.35 EUR per kilometre.",
            ),
            g(
                "expense-policy.md",
                "Business use of a private car is reimbursed at 0.30 EUR per kilometre.",
            ),
        ],
        ["0.35 EUR"],
    ),
    (
        "f03",
        "conflict",
        "Is there an allowance for home office equipment?",
        [
            g(
                "remote-work-policy-2024.md",
                "A home office allowance of 300 EUR is paid once per calendar year with the March payroll.",
            ),
            g("remote-work-policy-2022.md", "Additional equipment is provided on request."),
        ],
        ["300 EUR"],
    ),
    # --- relationship (multi-hop across documents) ----------------------------------------------
    (
        "l01",
        "relationship",
        "Where is personal data stored for the payroll processing supplier?",
        [
            g(
                "contract-nx-2024-008.md",
                "Processing of personal data under this agreement is governed by Data Processing Addendum DPA-2024-02.",
            ),
            g(
                "dpa-2024-02.md",
                "Personal data processed under DPA-2024-02 is stored in data centres located in Ireland and the Netherlands.",
            ),
        ],
        ["Ireland", "Netherlands"],
    ),
    (
        "l02",
        "relationship",
        "In which country does Kestrel Freight store our personal data?",
        [
            g(
                "contract-nx-2024-002.md",
                "Processing of personal data under this agreement is governed by Data Processing Addendum DPA-2023-07.",
            ),
            g(
                "dpa-2023-07.md",
                "Personal data processed under DPA-2023-07 is stored exclusively in data centres located in Germany.",
            ),
        ],
        ["Germany"],
    ),
    (
        "l03",
        "relationship",
        "How much notice must Solenne Cloud give before engaging a new subprocessor?",
        [
            g(
                "contract-nx-2024-004.md",
                "Processing of personal data under this agreement is governed by Data Processing Addendum DPA-2024-02.",
            ),
            g(
                "dpa-2024-02.md",
                "Subprocessors may only be engaged with 60 days prior written notice to Tallis Group.",
            ),
        ],
        ["60 days"],
    ),
    (
        "l04",
        "relationship",
        "Invoice INV-2024-0788 is from which supplier, and what is the termination notice in our agreement with them?",
        [
            g("invoice-2024-0788.pdf", "NORVIK IT SERVICES AS"),
            g(
                "contract-nx-2024-003.md",
                "Either party may terminate this agreement with 60 days written notice.",
            ),
        ],
        ["Norvik", "60 days"],
    ),
    (
        "l05",
        "relationship",
        "Which supply agreements are governed by DPA-2023-07?",
        [
            g(
                f"contract-nx-2024-00{n}.md",
                "Processing of personal data under this agreement is governed by Data Processing Addendum DPA-2023-07.",
            )
            for n in (1, 2, 5, 7, 9)
        ],
        ["NX-2024-001", "NX-2024-002", "NX-2024-005", "NX-2024-007", "NX-2024-009"],
    ),
    (
        "l06",
        "relationship",
        "What is the monthly fee of the supplier that billed invoice INV-2024-0613?",
        [
            g("invoice-2024-0613.pdf", "KESTREL FREIGHT GMBH"),
            g(
                "contract-nx-2024-002.md",
                "The monthly fee is 61,200 EUR, payable within 45 days of invoice.",
            ),
        ],
        ["61,200 EUR"],
    ),
    (
        "l07",
        "relationship",
        "Who is the CFO that must approve purchases above 50,000 EUR?",
        [
            g(
                "procurement-policy.md",
                "Purchases above 50,000 EUR require approval by the Chief Financial Officer.",
            ),
            g(
                "board-minutes-2024-q3.pdf",
                "The Board appointed Maria Lindqvist as Chief Financial Officer, effective 1 October 2024.",
            ),
        ],
        ["Maria Lindqvist"],
    ),
    # --- unanswerable (plausible, but not in the corpus) ------------------------------------------
    ("z01", "unanswerable", "What is the hotel limit per night in Tokyo?", [], []),
    ("z02", "unanswerable", "How many sick days per year are paid at full salary?", [], []),
    ("z03", "unanswerable", "What is the company car policy for sales managers?", [], []),
    ("z04", "unanswerable", "Who is the current Chief Executive Officer?", [], []),
    (
        "z05",
        "unanswerable",
        "What is the termination notice period in supply agreement NX-2024-011?",
        [],
        [],
    ),
    ("z06", "unanswerable", "What is the price of SKU PAL-XL-140?", [], []),
    ("z07", "unanswerable", "How long are customer support chat logs retained?", [], []),
    ("z08", "unanswerable", "What is the RoutePlanner v3 price per user?", [], []),
    ("z09", "unanswerable", "What was group revenue in 2024?", [], []),
    ("z10", "unanswerable", "What is the bonus scheme for warehouse staff?", [], []),
    ("z11", "unanswerable", "Which supplier provides catering services?", [], []),
    ("z12", "unanswerable", "What is the total amount due on invoice INV-2024-0999?", [], []),
    ("z13", "unanswerable", "How many days of paid volunteering leave do employees get?", [], []),
    ("z14", "unanswerable", "What is the password rotation interval?", [], []),
    ("z15", "unanswerable", "Who manages the Madrid warehouse?", [], []),
]


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def csv_rows(path: Path) -> str:
    import csv

    with path.open() as fh:
        reader = csv.reader(fh)
        header = next(reader)
        return "\n".join(
            "; ".join(f"{h}: {v}" for h, v in zip(header, row, strict=True)) for row in reader
        )


def main() -> None:
    ids = set()
    with (HERE / "questions.manual.jsonl").open("w") as fh:
        for qid, category, question, gold, facts in Q:
            assert qid not in ids, qid
            ids.add(qid)
            for item in gold:
                source = DOCS / SOURCE_FOR.get(item["doc"], item["doc"])
                text = csv_rows(source) if source.suffix == ".csv" else source.read_text()
                assert norm(item["quote"]) in norm(text), (qid, item)
            fh.write(
                json.dumps(
                    {
                        "id": qid,
                        "question": question,
                        "category": category,
                        "gold": gold,
                        "key_facts": facts,
                    }
                )
                + "\n"
            )
    print(f"{len(Q)} questions written")


if __name__ == "__main__":
    main()
