import sys
import unittest
from types import ModuleType
from unittest.mock import MagicMock, patch

from bson import ObjectId
from flask import Flask
import mongomock


class AfaDashboardChargeTests(unittest.TestCase):
    def test_dashboard_post_charges_both_wallets(self):
        client = mongomock.MongoClient()
        db_module = ModuleType("db")
        db_module.db = db = client.zico
        with patch.dict(sys.modules, {"db": db_module}):
            import afa_routes
            from customer_dashboard import customer_dashboard_bp

            app = Flask(__name__)
            app.secret_key = "test"
            app.register_blueprint(customer_dashboard_bp)
            app.register_blueprint(afa_routes.afa_bp)
            rules = [r for r in app.url_map.iter_rules()
                     if r.rule == "/api/afa/register" and "POST" in r.methods]
            self.assertEqual([r.endpoint for r in rules], ["afa.afa_register"])

            owner, agent = ObjectId(), ObjectId()
            db.users.insert_many([{"_id": owner, "role": "admin", "admin_level": "admin"},
                                  {"_id": agent, "role": "agent", "admin_id": owner}])
            db.afa_settings.insert_many([
                {"_id": "AFA_SETTINGS:LEVEL:admin", "scope": "admin_level", "price": 11},
                {"_id": f"AFA_SETTINGS:{owner}", "admin_id": owner, "price": 15},
            ])
            db.balances.insert_many([{"user_id": agent, "admin_id": owner, "amount": 20},
                                     {"user_id": owner, "amount": -50}])
            web = app.test_client()
            with web.session_transaction() as sess:
                sess.update(user_id=str(agent), role="agent", admin_id=str(ObjectId()))

            # Mongomock has no transactions. Run the successful callback on the in-memory collections.
            session = MagicMock()
            session.__enter__.return_value.with_transaction.side_effect = lambda callback: callback(None)
            with patch.object(client, "start_session", return_value=session), patch.object(afa_routes, "_clear_dashboard_cache_safely"):
                response = web.post("/api/afa/register", json={"name": "Example", "phone": "0200000000"})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.json["price"], 15)
            self.assertEqual(db.balances.find_one({"user_id": agent})["amount"], 5)
            self.assertEqual(db.balances.find_one({"user_id": owner})["amount"], -61)
            reg = db.afa_registrations.find_one({"_id": ObjectId(response.json["registration_id"])})
            for field, user, delta in [("charge_log_id", agent, -15), ("admin_charge_log_id", owner, -11)]:
                receipt = db.balance_logs.find_one({"_id": reg[field]})
                self.assertEqual((receipt["user_id"], receipt["delta"]), (user, delta))
            self.assertEqual(db.orders.count_documents({"afa_registration_id": reg["_id"]}), 1)
