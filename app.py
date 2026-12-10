import os
import sqlite3
from functools import wraps

import click
from flask import Flask, render_template, request, redirect, url_for, flash, abort
from flask_login import (LoginManager, UserMixin, login_user, logout_user,
                         login_required, current_user)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")
DB_PATH = os.environ.get("DATABASE_PATH", "inventory.db")
ROLES = ("admin", "staff")

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Please log in to continue."


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            sku TEXT UNIQUE NOT NULL,
            category TEXT,
            quantity INTEGER NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            reorder_level INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin', 'staff')),
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS stock_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            qty_change INTEGER NOT NULL,
            reason TEXT NOT NULL,
            user_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
    """)
    conn.commit()
    conn.close()


init_db()


def record_movement(conn, item_id, qty_change, reason, user_id):
    """The only place stock quantity changes. Caller must commit."""
    conn.execute("UPDATE items SET quantity = quantity + ? WHERE id = ?",
                 (qty_change, item_id))
    conn.execute(
        "INSERT INTO stock_movements (item_id, qty_change, reason, user_id) VALUES (?, ?, ?, ?)",
        (item_id, qty_change, reason, user_id),
    )


# ---------- Authentication ----------

class User(UserMixin):
    def __init__(self, row):
        self.id = str(row["id"])
        self.username = row["username"]
        self.role = row["role"]
        self._active = bool(row["is_active"])

    @property
    def is_active(self):
        return self._active


@login_manager.user_loader
def load_user(user_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    conn.close()
    return User(row) if row else None


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()

        if row and row["is_active"] and check_password_hash(row["password_hash"], password):
            login_user(User(row))
            next_page = request.args.get("next", "")
            if not next_page.startswith("/") or next_page.startswith("//"):
                next_page = url_for("index")
            return redirect(next_page)
        flash("Invalid username or password.")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been logged out.")
    return redirect(url_for("login"))


@app.cli.command("create-admin")
@click.option("--username", prompt=True)
@click.password_option()
def create_admin(username, password):
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, 'admin')",
            (username, generate_password_hash(password)),
        )
        conn.commit()
        print(f"Admin '{username}' created.")
    except sqlite3.IntegrityError:
        print("That username already exists.")
    finally:
        conn.close()


# ---------- User management (admin only) ----------

@app.route("/users")
@role_required("admin")
def list_users():
    conn = get_db()
    users = conn.execute("SELECT id, username, role, is_active FROM users ORDER BY username").fetchall()
    conn.close()
    return render_template("users.html", users=users, roles=ROLES)


@app.route("/users/new", methods=["POST"])
@role_required("admin")
def add_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "staff")

    if not username or len(password) < 8 or role not in ROLES:
        flash("Username is required, password must be at least 8 characters, and role must be valid.")
        return redirect(url_for("list_users"))

    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
            (username, generate_password_hash(password), role),
        )
        conn.commit()
        flash(f"User '{username}' created.")
    except sqlite3.IntegrityError:
        flash("That username already exists.")
    finally:
        conn.close()
    return redirect(url_for("list_users"))


@app.route("/users/<int:user_id>/toggle", methods=["POST"])
@role_required("admin")
def toggle_user(user_id):
    if user_id == int(current_user.id):
        flash("You cannot deactivate your own account.")
        return redirect(url_for("list_users"))
    conn = get_db()
    conn.execute("UPDATE users SET is_active = 1 - is_active WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()
    flash("User status updated.")
    return redirect(url_for("list_users"))


# ---------- Inventory ----------

@app.route("/")
@login_required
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
    conn.close()
    total_value = sum(i["quantity"] * i["unit_price"] for i in items)

    return render_template("index.html", items=items, search=search,
                           low_stock_only=low_stock_only, total_value=total_value)


@app.route("/items/new", methods=["GET", "POST"])
@role_required("admin", "staff")
def add_item():
    if request.method == "POST":
        try:
            name = request.form["name"].strip()
            sku = request.form["sku"].strip()
            category = request.form.get("category", "").strip()
            quantity = int(request.form.get("quantity", 0))
            unit_price = float(request.form.get("unit_price", 0))
            reorder_level = int(request.form.get("reorder_level", 0))
            if quantity < 0:
                raise ValueError

            conn = get_db()
            try:
                cur = conn.execute(
                    """INSERT INTO items (name, sku, category, quantity, unit_price, reorder_level)
                       VALUES (?, ?, ?, 0, ?, ?)""",
                    (name, sku, category, unit_price, reorder_level),
                )
                if quantity > 0:
                    record_movement(conn, cur.lastrowid, quantity,
                                    "Initial stock", int(current_user.id))
                conn.commit()
            finally:
                conn.close()
            flash("Item added.")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("SKU already exists.")
        except ValueError:
            flash("Quantity, price and reorder level must be valid non-negative numbers.")
    return render_template("form.html", item=None)


@app.route("/items/<int:item_id>/edit", methods=["GET", "POST"])
@role_required("admin", "staff")
def edit_item(item_id):
    conn = get_db()
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        conn.close()
        flash("Item not found.")
        return redirect(url_for("index"))

    if request.method == "POST":
        try:
            name = request.form["name"].strip()
            sku = request.form["sku"].strip()
            category = request.form.get("category", "").strip()
            new_qty = int(request.form.get("quantity", 0))
            unit_price = float(request.form.get("unit_price", 0))
            reorder_level = int(request.form.get("reorder_level", 0))
            if new_qty < 0:
                raise ValueError

            conn.execute(
                """UPDATE items SET name=?, sku=?, category=?, unit_price=?,
                   reorder_level=? WHERE id=?""",
                (name, sku, category, unit_price, reorder_level, item_id),
            )
            difference = new_qty - item["quantity"]
            if difference != 0:
                record_movement(conn, item_id, difference,
                                "Manual edit", int(current_user.id))
            conn.commit()
            conn.close()
            flash("Item updated.")
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("SKU already exists.")
        except ValueError:
            conn.rollback()
            flash("Quantity, price and reorder level must be valid non-negative numbers.")

    conn.close()
    return render_template("form.html", item=item)


@app.route("/items/<int:item_id>/adjust", methods=["POST"])
@role_required("admin", "staff")
def adjust_stock(item_id):
    change = int(request.form.get("change", 0))
    conn = get_db()
    try:
        row = conn.execute("SELECT quantity FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            flash("Item not found.")
        else:
            # Never go below zero; log only the change that actually happened
            applied = max(0, row["quantity"] + change) - row["quantity"]
            if applied != 0:
                record_movement(conn, item_id, applied,
                                "Quick adjust", int(current_user.id))
                conn.commit()
    finally:
        conn.close()
    return redirect(request.referrer or url_for("index"))


@app.route("/items/<int:item_id>/history")
@login_required
def item_history(item_id):
    conn = get_db()
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        conn.close()
        flash("Item not found.")
        return redirect(url_for("index"))
    movements = conn.execute(
        """SELECT m.*, u.username FROM stock_movements m
           LEFT JOIN users u ON u.id = m.user_id
           WHERE m.item_id = ? ORDER BY m.id DESC""",
        (item_id,),
    ).fetchall()
    conn.close()
    return render_template("history.html", item=item, movements=movements)


@app.route("/movements")
@login_required
def all_movements():
    conn = get_db()
    movements = conn.execute(
        """SELECT m.*, u.username, i.name AS item_name FROM stock_movements m
           JOIN items i ON i.id = m.item_id
           LEFT JOIN users u ON u.id = m.user_id
           ORDER BY m.id DESC LIMIT 200"""
    ).fetchall()
    conn.close()
    return render_template("history.html", item=None, movements=movements)


@app.route("/items/<int:item_id>/delete", methods=["POST"])
@role_required("admin")
def delete_item(item_id):
    conn = get_db()
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()
    flash("Item deleted. Its movement history is kept in the log.")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True)