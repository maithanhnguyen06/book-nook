import sqlite3
from contextlib import closing
from pathlib import Path

import click, requests, uuid
from flask import Flask, render_template, jsonify, request, redirect, url_for, flash, session, abort
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime

import os
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

app = Flask(__name__)

DATABASE = Path(__file__).resolve().parent / "books.db"
app.config["SECRET_KEY"] = os.environ["FLASK_SECRET_KEY"]

def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            flash("Du må logge inn for å se denne siden")
            return(redirect(url_for("login")))

        return view(*args, **kwargs)

    return wrapped_view

def get_db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection

def books_to_json(rows):
    books = []

    for row in rows:
        book = dict(row)
        book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]
        books.append(book)

    return jsonify(books)

def init_db():
    with closing(get_db()) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS books (
                openlibrary_key TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT,
                cover_url TEXT,
                publication_year INTEGER,
                popular_rank INTEGER,
                new_rank INTEGER
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user'
                CHECK (role IN ('user', 'admin'))
            )
        """)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_admin_only
            ON users(role)
            WHERE role = 'admin'
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS loans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            openlibrary_key TEXT NOT NULL,
            loan_date TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            returned_at TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (openlibrary_key) REFERENCES books(openlibrary_key)
            )
        """)

        connection.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_loan_per_user_book
            ON loans(user_id, openlibrary_key)
            WHERE returned_at IS NULL
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS reading_list (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                openlibrary_key TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, openlibrary_key),
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (openlibrary_key) REFERENCES books(openlibrary_key)
            )
        """)

        connection.commit()

def save_book(connection, book, popular_rank=None, new_rank=None):
    book_key = book.get("key")
    title = book.get("title")

    if not book_key or not title:
        return

    authors = book.get("author_name", [])
    if len(authors) > 2:
        author = ", ".join(authors[:2]) + " m.fl."
    else:
        author = ", ".join(authors) if authors else "Ukjent forfatter"

    cover_id = book.get("cover_i")
    cover_url = None

    if cover_id:
        cover_url = f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg"

    publication_year = book.get("first_publish_year")

    connection.execute("""
        INSERT INTO books (
            openlibrary_key,
            title,
            author,
            cover_url,
            publication_year,
            popular_rank,
            new_rank
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(openlibrary_key) DO UPDATE SET
            title = excluded.title,
            author = excluded.author,
            cover_url = COALESCE(excluded.cover_url, books.cover_url),
            publication_year = COALESCE(
                excluded.publication_year,
                books.publication_year
            ),
            popular_rank = COALESCE(
                excluded.popular_rank,
                books.popular_rank
            ),
            new_rank = COALESCE(
                excluded.new_rank,
                books.new_rank
            )
    """, (
        book_key,
        title,
        author,
        cover_url,
        publication_year,
        popular_rank,
        new_rank
    ))

def update_book_database():
    popular_response = requests.get(
        "https://openlibrary.org/trending/weekly.json",
        params={"limit": 30},
        timeout=30
    )
    popular_response.raise_for_status()
    popular_data = popular_response.json()

    current_year = datetime.now().year
    first_year = current_year - 4

    new_response = requests.get(
        "https://openlibrary.org/search.json",
        params={
            "q": f"first_publish_year:[{first_year} TO {current_year}]",
            "limit": 100,
            "fields": "key,title,author_name,cover_i,first_publish_year"
        },
        timeout=30
    )
    new_response.raise_for_status()
    new_data = new_response.json()

    popular_books = popular_data.get("works", [])
    new_books = new_data.get("docs", [])

    new_books = [
        book for book in new_books
        if book.get("first_publish_year")
    ]

    new_books.sort(
        key=lambda book: book["first_publish_year"],
        reverse=True
    )

    with closing(get_db()) as connection:
        with connection:
            connection.execute("""
                UPDATE books
                SET popular_rank = NULL,
                    new_rank = NULL
            """)

            popular_rank = 1

            for book in popular_books:
                if not book.get("cover_i"):
                    continue

                save_book(
                    connection,
                    book,
                    popular_rank=popular_rank
                )
                popular_rank += 1

            for new_rank, book in enumerate(new_books, start=1):
                save_book(
                    connection,
                    book,
                    new_rank=new_rank
                )

        return popular_rank - 1, len(new_books)

# Admintilgang
def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        user_id = session.get("user_id")

        if user_id is None:
            flash("Du må logge inn først.")
            return redirect(url_for("login"))

        with closing(get_db()) as connection:
            user = connection.execute("""
                SELECT role
                FROM users
                WHERE id = ?
            """, (user_id,)).fetchone()

        if user is None or user["role"] != "admin":
            flash("Du har ikke tilgang til administratorsiden.")
            return redirect(url_for("home"))

        return view(*args, **kwargs)

    return wrapped_view

init_db()

@app.cli.command("update-books")
def update_books_command():
    try:
        popular_count, new_count = update_book_database()
        click.echo(
            f"Oppdatering fullført: {popular_count} populære bøker og {new_count} nye bøker"
        )
    except requests.RequestException as error:
        raise click.ClickException(
            f"Kunne ikke hente data fra Open Library: {error}"
        )

@app.cli.command("create-admin")
def create_admin():
    with closing(get_db()) as connection:
        existing_admin = connection.execute("""
            SELECT id
            FROM users
            WHERE role = 'admin'
            LIMIT 1
        """).fetchone()

    if existing_admin:
        raise click.ClickException("Det finnes allerede en adminbruker")

    name = click.prompt("Navn")
    email = click.prompt("E-post").strip().lower()
    password = click.prompt(
        "Passord",
        hide_input=True,
        confirmation_prompt=True
    )

    if len(password) < 8:
        raise click.ClickException("Passordet må være minst 8 tegn")

    password_hash = generate_password_hash(password)

    try:
        with closing(get_db()) as connection:
            with connection:
                connection.execute("""
                    INSERT INTO users (name, email, password_hash, role)
                    VALUES (?, ?, ?, 'admin')
                """, (name, email, password_hash))

        click.echo("Adminbrukeren ble opprettet")

    except sqlite3.IntegrityError:
        raise click.ClickException("Adminbrukeren kunne ikke opprettes")

# Hjemmeside
@app.route("/")
@login_required
def home():
    return render_template("index.html", name=session["name"])

# Api
@app.route("/api/popular-books")
def popular_books():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            WHERE popular_rank IS NOT NULL
            AND cover_url IS NOT NULL
            ORDER BY popular_rank
            LIMIT 10
        """).fetchall()

    return books_to_json(rows)

@app.route("/api/new-books")
def new_books():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            WHERE new_rank IS NOT NULL
            ORDER BY publication_year DESC, new_rank ASC
            LIMIT 10
        """).fetchall()

    return books_to_json(rows)

@app.route("/api/discover-books")
def discover_books():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            WHERE cover_url IS NOT NULL
            ORDER BY RANDOM()
            LIMIT 10
        """).fetchall()

    return books_to_json(rows)

@app.route("/api/search")
@login_required
def search_books():
    query = request.args.get("q", "").rstrip()

    if len(query) < 2:
        return jsonify([])

    search_term = f"%{query}%"

    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url
            FROM books
            WHERE title LIKE ? COLLATE NOCASE
                OR AUTHOR LIKE ? COLLATE NOCASE
            ORDER BY title COLLATE NOCASE
            LIMIT 8
        """, (search_term, search_term)).fetchall()

    return books_to_json(rows)

# Bøker og sortering
@app.route("/books")
@login_required
def books():
    sort = request.args.get("sort", "title-asc")

    sort_options = {
        "title-asc": "title COLLATE NOCASE ASC",
        "title-desc": "title COLLATE NOCASE DESC",
        "author": "author COLLATE NOCASE ASC, title COLLATE NOCASE ASC",
        "year-newest": "publication_year IS NULL ASC, publication_year DESC",
        "year-oldest": "publication_year IS NULL ASC, publication_year ASC",
        "popular": "popular_rank IS NULL ASC, popular_rank ASC, title COLLATE NOCASE ASC"
    }

    order_by = sort_options.get(sort, sort_options["title-asc"])

    with closing(get_db()) as connection:
        rows = connection.execute(f"""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            ORDER BY {order_by}
        """).fetchall()

    books_list = []

    for row in rows:
        book = dict(row)

        book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]
        books_list.append(book)

    return render_template("books.html", books=books_list, current_sort=sort)

@app.route("/books/<book_id>")
@login_required
def book_detail(book_id):
    openlibrary_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        row = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            WHERE openlibrary_key = ?
        """, (openlibrary_key,)).fetchone()

    if row is None:
        abort(404)

    book = dict(row)
    book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]

    return render_template("book_detail.html", book=book)

# Utlån
@app.route("/books/<book_id>/borrow", methods=["POST"])
@login_required
def borrow_book(book_id):
    openlibrary_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        book = connection.execute("""
            SELECT openlibrary_key
            FROM books
            WHERE openlibrary_key = ?
        """, (openlibrary_key,)).fetchone()

        if book is None:
            abort(404)

        try:
            with connection:
                connection.execute("""
                    INSERT INTO loans (user_id, openlibrary_key)
                    VALUES (?, ?)
                """, (session["user_id"], openlibrary_key))

        except sqlite3.IntegrityError:
            flash("Du har allerede denne boka på utlån")
            return redirect(url_for("book_detail", book_id=book_id))

    flash("Boka er lagt til i utlånene dine")
    return redirect(url_for("book_detail", book_id=book_id))

@app.route("/loans")
@login_required
def loans():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT
                loans.id,
                loans.loan_date,
                loans.returned_at,
                books.openlibrary_key,
                books.title,
                books.author,
                books.cover_url,
                books.publication_year
            FROM loans
            JOIN books
                ON books.openlibrary_key = loans.openlibrary_key
            WHERE loans.user_id = ?
                AND loans.returned_at IS NULL
            ORDER BY loans.returned_at IS NOT NULL, loans.loan_date DESC 
        """, (session["user_id"],)).fetchall()

    loans_list = []

    for row in rows:
        loan = dict(row)
        loan["book_id"] = loan["openlibrary_key"].rsplit("/")[-1]
        loans_list.append(loan)

    return render_template("loans.html", loans=loans_list)

@app.route("/loans/<int:loan_id>/return", methods=["POST"])
@login_required
def return_book(loan_id):
    with closing(get_db()) as connection:
        with connection:
            result = connection.execute("""
                UPDATE loans
                SET returned_at = CURRENT_TIMESTAMP
                WHERE id = ?
                    AND user_id = ?
                    AND returned_at IS NULL
            """, (loan_id, session["user_id"]))

    if result.rowcount == 0:
        flash("Fant ikke et aktivt utlån som tilhører deg")
    else:
        flash("Boka er levert tilbake")

    return redirect(url_for("loans"))

# Leseliste
@app.route("/reading-list/add/<book_id>", methods=["POST"])
@login_required
def add_to_reading_list(book_id):
    openlibrary_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        book = connection.execute("""
            SELECT openlibrary_key
            FROM books
            WHERE openlibrary_key = ?
        """, (openlibrary_key,)).fetchone()

        if book is None:
            abort(404)

        with connection:
            cursor = connection.execute("""
                INSERT OR IGNORE INTO reading_list (user_id, openlibrary_key)
                VALUES (?, ?)
            """, (session["user_id"], openlibrary_key))

    if cursor.rowcount:
        flash("Boka ble lagt til i leselisten din")
    else:
        flash("Boka ligger allerede i leselisten din")

    return redirect(url_for("book_detail", book_id=book_id))

@app.route("/reading-list/remove/<book_id>", methods=["POST"])
@login_required
def remove_from_reading_list(book_id):
    openlibrary_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        with connection:
            connection.execute("""
                DELETE FROM reading_list
                WHERE user_id = ?
                  AND openlibrary_key = ?
            """, (session["user_id"], openlibrary_key))

    flash("Boka er fjernet fra leselisten")
    return redirect(url_for("reading_list"))

@app.route("/reading-list")
@login_required
def reading_list():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT
                books.openlibrary_key,
                books.title,
                books.author,
                books.cover_url,
                books.publication_year,
                reading_list.added_at
            FROM reading_list
            JOIN books
                ON books.openlibrary_key = reading_list.openlibrary_key
            WHERE reading_list.user_id = ?
            ORDER BY reading_list.added_at DESC
        """, (session["user_id"],)).fetchall()

    books = []

    for row in rows:
        book = dict(row)
        book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]
        books.append(book)

    return render_template("reading_list.html", books=books)

# Profil
@app.route("/profile")
@login_required
def profile():
    with closing(get_db()) as connection:
        user = connection.execute("""
            SELECT name, email
            FROM users
            WHERE id = ?
        """, (session["user_id"],)).fetchone()

        rows = connection.execute("""
            SELECT
                books.openlibrary_key,
                books.title,
                books.author,
                books.cover_url,
                books.publication_year,
                loans.loan_date,
                loans.returned_at
            FROM loans
            JOIN books
                ON books.openlibrary_key = loans.openlibrary_key
            WHERE loans.user_id = ?
                AND loans.returned_at is NOT NULL
            ORDER BY loans.returned_at DESC
        """, (session["user_id"],)).fetchall()

    returned_books = []

    for row in rows:
        book = dict(row)
        book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]
        returned_books.append(book)

    return render_template("profile.html", name=user["name"], email=user["email"], returned_books=returned_books)

# Registrering og innlogging
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or not password:
            flash("Vennligst fyll ut alle feltene")
            return render_template("register.html")

        if len(password) < 8:
            flash("Passordet må være minst 8 tegn")
            return render_template("register.html")

        password_hash = generate_password_hash(password)

        try:
            with closing(get_db()) as connection:
                with connection:
                    connection.execute("""
                        INSERT INTO users (name, email, password_hash)
                        VALUES (?, ?, ?)
                """, (name, email, password_hash))

        except sqlite3.IntegrityError:
            flash("Epostadressen er allerede registrert")
            return render_template("register.html")

        flash("Kontoen er opprettet")
        return redirect(url_for("login"))

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with closing(get_db()) as connection:
            user = connection.execute("""
                SELECT id, name, email, password_hash, role
                FROM users
                WHERE email =?
            """,
            (email,)
            ).fetchone()

        if user is None or not check_password_hash(
            user["password_hash"], password
        ):
            flash("E-postadressen eller passordet er feil")
            return render_template("login.html")

        session.clear()
        session["user_id"] = user["id"]
        session["name"] = user["name"]
        session["role"] = user["role"]

        return redirect(url_for("home"))
    
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("Du er nå logget ut")
    return redirect(url_for("login"))

# Kontoinnstillinger
@app.route("/settings", methods=["GET", "POST"])
@login_required
def account_settings():
    with closing(get_db()) as connection:
        user = connection.execute("""
            SELECT id, name, email, password_hash
            FROM users
            WHERE id = ?
        """, (session["user_id"],)).fetchone()

    if user is None:
        session.clear()
        flash("Fant ikke brukerkontoen. Logg inn på nytt")
        return redirect(url_for("login"))

    if request.method == "POST":
        action = request.form.get("action")

        if action == "update_profile":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()

            if not name or not email:
                flash("Fyll ut både navn og e-post")
                return redirect(url_for("account_settings"))

            try:
                with closing(get_db()) as connection:
                    with connection:
                        connection.execute("""
                            UPDATE users
                            SET name = ?, email = ?
                            WHERE id = ?
                        """, (name, email, session["user_id"]))

                session["name"] = name
                flash("Kontoinformasjonen er oppdatert")

            except sqlite3.IntegrityError:
                flash("E-postadressen er allerede registrert")

            return redirect(url_for("account_settings"))

        if action == "change_password":
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not check_password_hash(
                user["password_hash"],
                current_password
            ):
                flash("Nåværende passord er feil")
                return redirect(url_for("account_settings"))

            if len(new_password) < 8:
                flash("Det nye passordet må være minst 8 tegn")
                return redirect(url_for("account_settings"))

            if new_password != confirm_password:
                flash("De nye passordene er ikke like")
                return redirect(url_for("account_settings"))

            password_hash = generate_password_hash(new_password)

            with closing(get_db()) as connection:
                with connection:
                    connection.execute("""
                        UPDATE users
                        SET password_hash = ?
                        WHERE id = ?
                    """, (password_hash, session["user_id"]))

            flash("Passordet er endret.")
            return redirect(url_for("account_settings"))

        flash("Ukjent handling.")
        return redirect(url_for("account_settings"))

    return render_template(
        "settings.html",
        name=user["name"],
        email=user["email"]
    )

# Adminside
@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_template("admin.html")

@app.route("/admin/users")
@admin_required
def admin_users():
    with closing(get_db()) as connection:
        users = connection.execute("""
            SELECT id, name, email, role
            FROM users
            ORDER BY name COLLATE NOCASE
        """).fetchall()

    return render_template("admin_users.html", users=users)

@app.route("/admin/loans")
@admin_required
def admin_loans():
    with closing(get_db()) as connection:
        loans = connection.execute("""
            SELECT
                loans.id,
                loans.loan_date,
                users.id AS user_id,
                users.name AS user_name,
                users.email AS user_email,
                books.openlibrary_key,
                books.title,
                books.author,
                books.cover_url,
                books.publication_year
            FROM loans
            JOIN users
                ON users.id = loans.user_id
            JOIN books
                ON books.openlibrary_key = loans.openlibrary_key
            WHERE loans.returned_at IS NULL
            ORDER BY loans.loan_date DESC
        """).fetchall()

    return render_template("admin_loans.html", loans=loans)

@app.route("/admin/users/<int:user_id>")
@admin_required
def admin_user_detail(user_id):
    with closing(get_db()) as connection:
        user = connection.execute("""
            SELECT id, name, email, role
            FROM users
            WHERE id = ?
        """, (user_id,)).fetchone()

        if user is None:
            abort(404)

        loans = connection.execute("""
            SELECT
                loans.id,
                loans.loan_date,
                loans.returned_at,
                books.openlibrary_key,
                books.title,
                books.author,
                books.cover_url,
                books.publication_year
            FROM loans
            JOIN books
                ON books.openlibrary_key = loans.openlibrary_key
            WHERE loans.user_id = ?
            ORDER BY loans.loan_date DESC
        """, (user_id,)).fetchall()

    return render_template(
        "admin_user_detail.html",
        user=user,
        loans=loans
    )

@app.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_user(user_id):
    with closing(get_db()) as connection:
        user = connection.execute("""
            SELECT id, name, email, role
            FROM users
            WHERE id = ?
        """, (user_id,)).fetchone()

    if user is None:
        abort(404)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()

        if not name or not email:
            flash("Navn og e-post må fylles u.")
            return render_template("admin_edit_user.html", user=user)

        try:
            with closing(get_db()) as connection:
                with connection:
                    connection.execute("""
                        UPDATE users
                        SET name = ?, email = ?
                        WHERE id = ?
                    """, (name, email, user_id))

            flash("Brukerinformasjonen er oppdatert")
            return redirect(
                url_for("admin_user_detail", user_id=user_id)
            )

        except sqlite3.IntegrityError:
            flash("E-postadressen er allerede brukt")
            return render_template("admin_edit_user.html", user=user)

    return render_template("admin_edit_user.html", user=user)


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def admin_delete_user(user_id):
    if user_id == session["user_id"]:
        flash("Du kan ikke slette kontoen du er logget inn med")
        return redirect(url_for("admin_users"))

    with closing(get_db()) as connection:
        user = connection.execute("""
            SELECT id, role
            FROM users
            WHERE id = ?
        """, (user_id,)).fetchone()

        if user is None:
            abort(404)

        if user["role"] == "admin":
            flash("Adminbrukeren kan ikke slettes her")
            return redirect(url_for("admin_users"))

        with connection:
            connection.execute(
                "DELETE FROM loans WHERE user_id = ?",
                (user_id,)
            )
            connection.execute(
                "DELETE FROM reading_list WHERE user_id = ?",
                (user_id,)
            )
            connection.execute(
                "DELETE FROM users WHERE id = ?",
                (user_id,)
            )

    flash("Brukeren og brukerens utlån og leseliste er slettet")
    return redirect(url_for("admin_users"))

@app.route("/admin/books")
@admin_required
def admin_books():
    with closing(get_db()) as connection:
        rows = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            ORDER BY title COLLATE NOCASE
        """).fetchall()

    books_list = []

    for row in rows:
        book = dict(row)
        book["id"] = book["openlibrary_key"].rsplit("/", 1)[-1]
        books_list.append(book)

    return render_template("admin_books.html", books=books_list)

@app.route("/admin/books/new", methods=["GET", "POST"])
@admin_required
def admin_new_book():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        author = request.form.get("author", "").strip()
        cover_url = request.form.get("cover_url", "").strip() or None
        year_text = request.form.get("publication_year", "").strip()

        if not title:
            flash("Tittel må fylles ut")
            return render_template("admin_book_form.html", book=request.form, is_edit=False)

        try:
            year = int(year_text) if year_text else None
            if year is not None and not 0 <= year <= 9999:
                raise ValueError
        except ValueError:
            flash("Publiseringsåret må være et gyldig årstall")
            return render_template("admin_book_form.html", book=request.form, is_edit=False)

        book_key = f"/works/LOCAL-{uuid.uuid4().hex[:12]}"

        with closing(get_db()) as connection:
            with connection:
                connection.execute("""
                    INSERT INTO books (
                        openlibrary_key, title, author, cover_url, publication_year
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (book_key, title, author or None, cover_url, year))

        flash("Boka ble lagt til")
        return redirect(url_for("admin_books"))

    return render_template("admin_book_form.html", book={}, is_edit=False)

@app.route("/admin/books/<book_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_book(book_id):
    book_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        row = connection.execute("""
            SELECT openlibrary_key, title, author, cover_url, publication_year
            FROM books
            WHERE openlibrary_key = ?
        """, (book_key,)).fetchone()

    if row is None:
        abort(404)

    book = dict(row)

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        author = request.form.get("author", "").strip()
        cover_url = request.form.get("cover_url", "").strip() or None
        year_text = request.form.get("publication_year", "").strip()

        if not title:
            flash("Tittel må fylles ut.")
            return render_template("admin_book_form.html", book=request.form, is_edit=True)

        try:
            year = int(year_text) if year_text else None
            if year is not None and not 0 <= year <= 9999:
                raise ValueError
        except ValueError:
            flash("Publiseringsåret må være et gyldig årstall")
            return render_template("admin_book_form.html", book=request.form, is_edit=True)

        with closing(get_db()) as connection:
            with connection:
                connection.execute("""
                    UPDATE books
                    SET title = ?, author = ?, cover_url = ?, publication_year = ?
                    WHERE openlibrary_key = ?
                """, (title, author or None, cover_url, year, book_key))

        flash("Bokdetaljene ble oppdatert")
        return redirect(url_for("admin_books"))

    book["id"] = book_id
    return render_template("admin_book_form.html", book=book, is_edit=True)


@app.route("/admin/books/<book_id>/delete", methods=["POST"])
@admin_required
def admin_delete_book(book_id):
    book_key = f"/works/{book_id}"

    with closing(get_db()) as connection:
        book = connection.execute("""
            SELECT title
            FROM books
            WHERE openlibrary_key = ?
        """, (book_key,)).fetchone()

        if book is None:
            abort(404)

        linked_loan = connection.execute("""
            SELECT 1 FROM loans
            WHERE openlibrary_key = ?
            LIMIT 1
        """, (book_key,)).fetchone()

        linked_reading_list = connection.execute("""
            SELECT 1 FROM reading_list
            WHERE openlibrary_key = ?
            LIMIT 1
        """, (book_key,)).fetchone()

        if linked_loan or linked_reading_list:
            flash("Boka kan ikke slettes fordi den er knyttet til utlån eller leselister")
            return redirect(url_for("admin_books"))

        with connection:
            connection.execute("""
                DELETE FROM books
                WHERE openlibrary_key = ?
            """, (book_key,))

    flash("Boka ble slettet")
    return redirect(url_for("admin_books"))

if __name__ == "__main__":
    app.run(debug=True)