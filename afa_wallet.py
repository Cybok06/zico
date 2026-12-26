"""Commit both AFA wallet debits, their receipts, and the order together."""
from datetime import datetime

from bson import ObjectId
from pymongo import ReturnDocument

from db import db


class AfaChargeError(ValueError):
    pass


def charge_registration(reg, order, customer_wallet, actor_fields, *, new):
    reg_id = reg["_id"]
    owner = order["admin_id"]
    amount = order["agent_wallet_debit_total"]
    base = order["admin_wallet_debit_total"]
    now = datetime.utcnow()

    def commit(session):
        if new:
            db.afa_registrations.insert_one(dict(reg), session=session)
        else:
            claim = db.afa_registrations.update_one(
                {"_id": reg_id, "admin_id": reg["admin_id"], "charged": {"$ne": True},
                 "refunded": {"$ne": True}},
                {"$set": {"charged": True}}, session=session,
            )
            if not claim.matched_count:
                raise AfaChargeError("Registration already charged, refunded, or unavailable.")

        def debit(query, value, is_admin):
            update = {"$inc": {"amount": -value}, "$set": {"updated_at": now, "admin_id": owner}}
            if is_admin:
                update["$setOnInsert"] = {"user_id": owner, "created_at": now, "currency": "GHS"}
            wallet = db.balances.find_one_and_update(
                query, update, upsert=is_admin, return_document=ReturnDocument.AFTER, session=session,
            )
            if wallet is None:
                raise AfaChargeError("Insufficient agent wallet balance.")
            after = round(float(wallet["amount"]), 2)
            label = "admin base debit" if is_admin else "charge"
            receipt = db.balance_logs.insert_one({
                **actor_fields, "balance_id": wallet["_id"], "user_id": wallet["user_id"],
                "admin_id": owner, "order_id": order["order_id"], "created_at": now,
                "action": "purchase_debit" if is_admin else "withdraw", "delta": -value,
                "amount_before": round(after + value, 2), "amount_after": after,
                "currency": wallet.get("currency", "GHS"), "note": f"AFA registration {label} ({reg_id})",
                "labels": ["afa_registration_debit"] + (["admin_base_debit"] if is_admin else []),
            }, session=session)
            return receipt.inserted_id, after

        agent_log, agent_after = debit({"_id": customer_wallet["_id"], "amount": {"$gte": amount}}, amount, False)
        candidates = [owner, str(owner)]
        if ObjectId.is_valid(str(owner)):
            candidates.append(ObjectId(str(owner)))
        admin_log, admin_after = debit({"user_id": {"$in": candidates}}, base, True)
        db.afa_registrations.update_one({"_id": reg_id}, {"$set": {
            "charged": True, "amount": amount, "charged_amount": amount, "charged_at": now,
            "charged_by": reg["charged_by"], "charge_log_id": agent_log, "admin_charge_log_id": admin_log,
            "admin_wallet_debit_total": base, "agent_wallet_debit_total": amount,
            "wallet_debit_status": "completed", "updated_at": now,
        }}, session=session)
        db.orders.insert_one(dict(order), session=session)
        return agent_after, admin_after

    with db.client.start_session() as session:
        return session.with_transaction(commit)
