"""Calculator against every amount the desk has recorded, and the PRIMER's worked example: python eval/test_calculator.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app as service


def main() -> None:
    claims = service.all_rows("SELECT * FROM claims WHERE payable_amount IS NOT NULL")
    wrong = []
    for claim in claims:
        got = service.calculate_payable(claim, service.claim_policy(claim["claim_no"])[1]).amount
        if abs(got - claim["payable_amount"]) > 1:
            wrong.append((claim["claim_no"], got, claim["payable_amount"]))
    print(f"recorded amounts: {len(claims) - len(wrong)} of {len(claims)} match", *wrong[:10])

    items = [{"material": m, "category": "body", "action": "replace", "part_cost": p, "labour_cost": w}
             for m, p, w in (("metal", 18000, 4000), ("plastic", 6000, 1000), ("glass", 5000, 500))]
    claim = {"loss_date": "2026-11-02", "cause": "collision"}
    policy = {"start_date": "2026-08-10", "registration_date": "2023-03-15", "engine_cc": 1197, "idv": 600000, "voluntary_deductible": 2500, "addons": ""}
    primer = [service.calculator().payable(claim, {**policy, "start_date": d}, items, 0).amount for d in ("2026-08-10", "2026-10-20")]
    print("PRIMER example:", primer)
    capped = service.calculator().payable(claim, {**policy, "start_date": "2026-12-16", "addons": "CON"},
                                          items + [{"material": "consumable", "category": "consumable", "action": "replace", "part_cost": 6800, "labour_cost": 0}], 0).amount
    assert capped == primer[1] + 5000, "the version 5 consumables cap"
    for claim in service.all_rows("SELECT * FROM claims WHERE payable_amount IS NULL AND status IN ('surveyed','assessed','referred')"):
        service.calculate_payable(claim, service.claim_policy(claim["claim_no"])[1])  # no open claim may crash it
    assert not wrong and primer == [23500, 23600]


if __name__ == "__main__":
    main()
