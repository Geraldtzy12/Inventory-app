import os
import sqlite3
from flask import Flask, render_template, request, redirect, url_for, flash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")
DB_PATH = os.environ.get("DATABASE_PATH", "inventory.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sku TEXT UNIQUE NOT NULL,
            category TEXT,
            quantity INTEGER NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            reorder_level INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


init_db()  # runs when the app starts, including under gunicorn


@app.route("/")
def index():
    search = request.args.get("q", "").strip()
    low_stock_only = request.args.get("low") == "1"

    query = "SELECT * FROM items WHERE 1=1"
    params = []
    if search:
        query += " AND (name LIKE ? OR sku LIKE ? OR category LIKE ?)"
        params += [f"%{search}%"] * 3
    if low_stock_only:
        query += " AND quantity <= reorder_level"
    query += " ORDER BY name"

    conn = get_db()
    items = conn.execute(query, params).fetchall()
    total_value = sum(i["quantity"] * i["unit_price"] for i in items)
    conn.close()

    return render_template("index.html", items=items, search=search,
                           low_stock_only=low_stock_only, total_value=total_value)


@app.route("/items/new", methods=["GET", "POST"])
def add_item():
    if request.method == "POST":
        try:
            conn = get_db()
            conn.execute(
                """INSERT INTO items (name, sku, category, quantity, unit_price, reorder_level)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    request.form["name"].strip(),
                    request.form["sku"].strip(),
                    request.form.get("category", "").strip(),
                    int(request.form.get("quantity", 0)),
                    float(request.form.get("unit_price", 0)),
                    int(request.form.get("reorder_level", 0)),
                ),
            )
            conn.commit()
            conn.close()
            flash("Item added.")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("SKU already exists.")
        except ValueError:
            flash("Quantity, price and reorder level must be numbers.")
    return render_template("form.html", item=None)


@app.route("/items/<int:item_id>/edit", methods=["GET", "POST"])
def edit_item(item_id):
    conn = get_db()
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        conn.close()
        flash("Item not found.")
        return redirect(url_for("index"))

    if request.method == "POST":
        try:
            conn.execute(
                """UPDATE items SET name=?, sku=?, category=?, quantity=?,
                   unit_price=?, reorder_level=? WHERE id=?""",
                (
                    request.form["name"].strip(),
                    request.form["sku"].strip(),
                    request.form.get("category", "").strip(),
                    int(request.form.get("quantity", 0)),
                    float(request.form.get("unit_price", 0)),
                    int(request.form.get("reorder_level", 0)),
                    item_id,
                ),
            )
            conn.commit()
            conn.close()
            flash("Item updated.")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("SKU already exists.")
        except ValueError:
            flash("Quantity, price and reorder level must be numbers.")

    conn.close()
    return render_template("form.html", item=item)


@app.route("/items/<int:item_id>/adjust", methods=["POST"])
def adjust_stock(item_id):
    """Quick +1 / -1 stock change from the list page."""
    change = int(request.form.get("change", 0))
    conn = get_db()
    conn.execute(
        "UPDATE items SET quantity = MAX(0, quantity + ?) WHERE id = ?",
        (change, item_id),
    )
    conn.commit()
    conn.close()
    return redirect(request.referrer or url_for("index"))


@app.route("/items/<int:item_id>/delete", methods=["POST"])
def delete_item(item_id):
    conn = get_db()
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    flash("Item deleted.")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True)