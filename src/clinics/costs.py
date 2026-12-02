"""What clinic revenue pays for: every CLP 1,000 billed, split into who receives it.

All figures last twelve months (LTM), per CLP 1,000 of revenue:

* staff                      employee benefits expense; where an issuer does not tag it (CLC from
                             2024), cash paid to and on behalf of employees, which matches the
                             expense to the peso at Indisa and runs 9-12% below it at RedSalud
* suppliers and other costs  cost of sales + distribution + administrative expenses, less staff,
                             depreciation and the credit losses inside them: medical fees paid to
                             doctors who are not employees, drugs and supplies, services, rent
* credit losses              the LTM charge from credit.py (IFRS 9 line, or the allowance estimate)
* depreciation and amortisation, net finance costs, income tax
* other income and expenses  what is left: other gains and losses outside the operating lines
* profit                     profit (loss) for the period

The items add up to 1,000 by construction. A loss, a tax credit or net other income appear as
negative amounts.

`collected` is cash received from customers per CLP 1,000 of revenue. It is above 1,000 at every
issuer and well above it at CLC and RedSalud, which appear to collect fees on behalf of doctors
and pass them on: those fees are not in revenue, so what a patient pays in total is more than
what the clinic bills.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import _col, _wide

ITEMS = {
    # column: label
    "staff": "Staff",
    "suppliers_other": "Suppliers and medical fees",
    "credit_losses": "Credit losses",
    "depreciation_amortisation": "Depreciation and amortisation",
    "net_finance_costs": "Net finance costs",
    "income_tax": "Income tax",
    "other": "Other, net",
    "profit": "Profit (loss)",
}
COLUMNS = ["issuer", "period", "revenue_ltm", *ITEMS, "staff_source", "collected"]


def compute(statements: pd.DataFrame, credit_detail: pd.DataFrame) -> pd.DataFrame:
    w = _wide(statements)
    c = lambda name: _col(w, name)  # noqa: E731
    revenue = c("revenue")
    expense = c("employee_benefits_expense")
    staff = expense.where(expense.notna(), c("payments_to_employees"))
    source = np.where(expense.notna(), "expense", np.where(staff.notna(), "cash paid", ""))

    cl = credit_detail.set_index(["issuer", "period"]).reindex(w.index)
    charge = cl["charge_ltm"]
    face = cl["face_ltm"].fillna(0.0)
    inside_costs = (charge - face).clip(lower=0).fillna(0.0)  # the part sitting in cost of sales / admin

    opex = c("cost_of_sales") + c("distribution_costs") + c("administrative_expense")
    da = c("depreciation_amortisation")
    parts = {
        "staff": staff,
        "suppliers_other": opex - da - inside_costs - staff,
        "credit_losses": charge,
        "depreciation_amortisation": da,
        "net_finance_costs": c("finance_costs") - c("finance_income").fillna(0.0),
        "income_tax": c("income_tax"),
        "profit": c("profit_loss"),
    }
    frame = pd.DataFrame(parts)
    frame["other"] = revenue - frame.sum(axis=1, min_count=len(parts))
    per = frame.div(revenue.where(revenue > 0), axis=0) * 1000
    per["revenue_ltm"] = revenue / 1e9
    per["staff_source"] = source
    per["collected"] = c("receipts_from_customers") / revenue.where(revenue > 0) * 1000
    out = per.reset_index()
    out = out.dropna(subset=["staff", "suppliers_other", "profit"])
    return out.reindex(columns=COLUMNS).reset_index(drop=True)
