import csv
import io
import os
import tempfile
import unittest

import app


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app.DB_PATH = os.path.join(self.tmp.name, "test.sqlite")
        app.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_defaults_initial_history_and_persistence(self):
        pid = app.create_product({"name": "Widget", "sku": "W-1", "price": 2.5})
        row = app.products()[0]
        self.assertEqual((row["quantity"], row["low_stock_threshold"]), (0, 5))
        pid2 = app.create_product({"name": "Gizmo", "sku": "G-1", "quantity": 7})
        self.assertEqual(next(p["quantity"] for p in app.products() if p["id"] == pid2), 7)
        self.assertEqual(app.history(pid2)[0]["reason"], "Initial stock")
        # Reopen through another connection to verify SQLite-backed state.
        self.assertEqual(len(app.products()), 2)
        self.assertEqual(app.history(pid), [])

    def test_sku_unique_case_insensitive_and_product_edit_delete(self):
        pid = app.create_product({"name": "Widget", "sku": "X"})
        with self.assertRaises(Exception):
            app.create_product({"name": "Duplicate", "sku": "x"})
        app.update_product(pid, {"name": "Renamed", "sku": "X", "price": 3.75, "low_stock_threshold": 2})
        row = app.products()[0]
        self.assertEqual((row["name"], row["price"], row["low_stock_threshold"]), ("Renamed", 3.75, 2))
        with app.connect() as db:
            db.execute("DELETE FROM products WHERE id=?", (pid,))
        self.assertEqual(app.products(), [])

    def test_adjustment_history_nonnegative_and_quantity_not_editable(self):
        pid = app.create_product({"name": "Widget", "sku": "X", "quantity": 5})
        app.adjust(pid, 3, "Delivery")
        app.adjust(pid, -2, "Sale")
        self.assertEqual(app.products()[0]["quantity"], 6)
        history = app.history(pid)
        self.assertEqual([(h["delta"], h["reason"]) for h in history], [(-2, "Sale"), (3, "Delivery"), (5, "Initial stock")])
        self.assertTrue(all(h["created_at"] for h in history))
        with self.assertRaises(ValueError):
            app.adjust(pid, -7, "Too much")
        with self.assertRaises(ValueError):
            app.adjust(pid, 0, "No change")
        self.assertEqual(app.products()[0]["quantity"], 6)
        app.update_product(pid, {"name": "Widget", "sku": "X", "price": 0, "low_stock_threshold": 5, "quantity": 99})
        self.assertEqual(app.products()[0]["quantity"], 6)

    def test_csv_export_fields_escaping_filtering_and_read_only(self):
        app.create_product({"name": 'Widget, "Deluxe"', "sku": "W;1", "price": 2.5, "quantity": 2, "low_stock_threshold": 3})
        app.create_product({"name": "Other", "sku": "O-1", "price": 1, "quantity": 8, "low_stock_threshold": 3})

        all_csv = app.products_csv()
        self.assertTrue(all_csv.startswith("\ufeff"))
        all_rows = list(csv.DictReader(io.StringIO(all_csv.lstrip("\ufeff"))))
        self.assertEqual(len(all_rows), 2)
        widget = next(row for row in all_rows if row["sku"] == "W;1")
        self.assertEqual(widget["name"], 'Widget, "Deluxe"')
        self.assertEqual(widget["quantity"], "2")
        self.assertEqual(widget["low_stock_threshold"], "3")
        self.assertEqual(set(widget), {"id", "name", "sku", "price", "quantity", "low_stock_threshold", "created_at"})

        filtered = list(csv.DictReader(io.StringIO(app.products_csv("Widget", True).lstrip("\ufeff"))))
        self.assertEqual([row["name"] for row in filtered], ['Widget, "Deluxe"'])
        self.assertEqual(len(app.products()), 2)

    def test_search_and_individual_low_stock_threshold(self):
        app.create_product({"name": "Alpha", "sku": "A", "quantity": 4, "low_stock_threshold": 4})
        app.create_product({"name": "Beta", "sku": "B", "quantity": 4, "low_stock_threshold": 3})
        app.create_product({"name": "Gamma", "sku": "G", "quantity": 0, "low_stock_threshold": 0})
        self.assertEqual([p["name"] for p in app.products(search="alp")], ["Alpha"])
        self.assertEqual([p["name"] for p in app.products(low=True)], ["Alpha", "Gamma"])


if __name__ == "__main__":
    unittest.main()
