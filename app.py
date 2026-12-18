# app.py
# Production-ready Flask app with factory pattern and SQLAlchemy
import os
import uuid
import qrcode
import csv
import random
import string
from io import StringIO, BytesIO
from datetime import datetime, timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, send_file, current_app
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func
from flask_bcrypt import Bcrypt
from flask_login import (
    LoginManager, UserMixin, login_user,
    login_required, logout_user, current_user
)
from werkzeug.utils import secure_filename

# ========================
# EXTENSIONS
# ========================

db = SQLAlchemy()
bcrypt = Bcrypt()
login_manager = LoginManager()
login_manager.login_view = "login"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ========================
# HELPERS
# ========================

def ist_now():
    return datetime.utcnow() + timedelta(hours=5, minutes=30)

# ========================
# MODELS
# ========================

class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    pw_hash = db.Column(db.String(200), nullable=False)
    full_name = db.Column(db.String(120))
    email = db.Column(db.String(120))
    role = db.Column(db.String(50), default='collector')
    is_approved = db.Column(db.Boolean, default=False)

class Site(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(140), nullable=False)
    code = db.Column(db.String(20), nullable=False, unique=True)
    description = db.Column(db.Text)

class Carcass(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(4), unique=True, nullable=False)

    site_id = db.Column(db.Integer, db.ForeignKey('site.id'))
    reporter_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    species = db.Column(db.String(140))
    animal_type = db.Column(db.String(50))
    encounter_type = db.Column(db.String(50), default='Roadkill')
    datetime_found = db.Column(db.DateTime, default=ist_now)
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    notes = db.Column(db.Text)

    site = db.relationship('Site')
    reporter = db.relationship('User')
    samples = db.relationship('Sample', backref='carcass', lazy=True)

class Sample(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    carcass_id = db.Column(db.Integer, db.ForeignKey('carcass.id'))
    uuid = db.Column(db.String(36), nullable=False, unique=True)
    label = db.Column(db.String(120), nullable=False, unique=True)
    sample_type = db.Column(db.String(60))
    collected_by = db.Column(db.String(120))
    collected_at = db.Column(db.DateTime, default=ist_now)
    storage = db.Column(db.String(120))
    notes = db.Column(db.Text)
    qr_path = db.Column(db.String(300))
    
    # --- NEW COLUMNS FOR RESULTS ---
    status = db.Column(db.String(50), default='Pending')
    processing_result = db.Column(db.Text)

@login_manager.user_loader
def load_user(user_id):
    try:
        return User.query.get(int(user_id))
    except Exception:
        return None

# ========================
# DB INIT
# ========================

def init_db():
    if not User.query.filter_by(username="admin").first():
        hashed = bcrypt.generate_password_hash("admin").decode("utf-8")
        admin = User(
            username="admin",
            pw_hash=hashed,
            full_name="Administrator",
            role="admin",
            is_approved=True
        )
        db.session.add(admin)
        db.session.commit()

def setup_database(app):
    with app.app_context():
        db.create_all()
        init_db()

# ========================
# HELPERS FOR LABELS
# ========================

def generate_unique_carcass_code():
    chars = string.ascii_uppercase + string.digits
    while True:
        code = ''.join(random.choices(chars, k=4))
        if not Carcass.query.filter_by(code=code).first():
            return code

def next_sequence_for_site_date(site_code, date_str):
    like_prefix = f"{site_code}-{date_str}-%"
    count = Sample.query.filter(Sample.label.like(like_prefix)).count()
    return count + 1

def make_label(site_code, dt, seq, sample_type):
    date_str = dt.strftime('%Y%m%d')
    seq_str = str(seq).zfill(3)
    type_code = ''.join([c for c in (sample_type or 'UNK').upper() if c.isalpha()])[:3]
    rand = uuid.uuid4().hex[:4].upper()
    return f"{site_code}-{date_str}-{seq_str}-{type_code}-{rand}"

def generate_qr_for_label(label):
    img = qrcode.make(label)
    fname = secure_filename(f"{label}.png")
    path = os.path.join(current_app.config["LABEL_DIR"], fname)
    img.save(path)
    return path

def get_carcasses_by_label_suffix(suffix):
    """
    Searches for samples ending with the given 4-character suffix 
    and returns a list of unique associated carcass objects.
    """
    if not suffix or len(suffix) != 4:
        return []
        
    suffix = suffix.upper() # Match uppercase label pattern
    matching_samples = Sample.query.filter(Sample.label.like(f"%-{suffix}")).all()
    
    # Extract unique carcasses using a set to filter out duplicate matches
    carcasses = {s.carcass for s in matching_samples if s.carcass}
    return list(carcasses)

def species_counts():
    """Encounters per species, keyed by lower-case name so form lists match case-insensitively."""
    rows = (
        db.session.query(func.lower(Carcass.species), func.count(Carcass.id))
        .filter(Carcass.species.isnot(None), Carcass.species != '')
        .group_by(func.lower(Carcass.species))
        .all()
    )
    return {name: n for name, n in rows}

def species_by_frequency():
    """Distinct recorded species, most-encountered first (ties alphabetical)."""
    n = func.count(Carcass.id)
    rows = (
        db.session.query(Carcass.species, n)
        .filter(Carcass.species.isnot(None), Carcass.species != '')
        .group_by(Carcass.species)
        .order_by(n.desc(), Carcass.species)
        .all()
    )
    return [r[0] for r in rows]

# ========================
# APPLICATION FACTORY
# ========================

def create_app():
    app = Flask(__name__)

    # make datetime available in jinja templates if needed
    from datetime import datetime as dt
    app.jinja_env.globals['datetime'] = dt

    app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'replace-this')
    app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///' + os.path.join(BASE_DIR, 'roadkill.db'))
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    label_dir = os.path.join(BASE_DIR, 'static', 'labels')
    os.makedirs(label_dir, exist_ok=True)
    app.config['LABEL_DIR'] = label_dir

    db.init_app(app)
    bcrypt.init_app(app)
    login_manager.init_app(app)

    register_routes(app)
    app.jinja_env.globals['is_admin'] = is_admin
    setup_database(app)

    return app

# ========================
# ROUTES
# ========================

def is_admin():
    return current_user.is_authenticated and getattr(current_user, 'role', None) == "admin"

def register_routes(app):

    # ---------------- HOME ----------------
    @app.route('/')
    def index():
        sites = Site.query.all()
        # Fetch dynamic lists for the search dropdowns
        all_species = species_by_frequency()
        all_sample_types = sorted([r[0] for r in db.session.query(Sample.sample_type).distinct().filter(Sample.sample_type.isnot(None)).all()])
        
        return render_template('index.html', sites=sites, all_species=all_species, all_sample_types=all_sample_types)

    # ---------------- SEARCH LABELS BY SPECIES & TYPE ----------------
    @app.route('/search_labels')
    @login_required
    def search_labels():
        species = request.args.get('species', '')
        sample_type = request.args.get('sample_type', '')
        
        # Start a query joining Sample to Carcass so we can filter by Carcass.species
        query = Sample.query.join(Carcass)
        
        if species:
            query = query.filter(Carcass.species == species)
        if sample_type:
            query = query.filter(Sample.sample_type == sample_type)
            
        # Execute the search
        matching_samples = query.order_by(Sample.collected_at.desc()).all()
        
        # Re-fetch context for the dashboard
        sites = Site.query.all()
        all_species = species_by_frequency()
        all_sample_types = sorted([r[0] for r in db.session.query(Sample.sample_type).distinct().filter(Sample.sample_type.isnot(None)).all()])
        
        return render_template(
            'index.html', 
            sites=sites, 
            all_species=all_species, 
            all_sample_types=all_sample_types,
            label_results=matching_samples,
            selected_species=species,
            selected_type=sample_type
        )

    # ---------------- RESET ADMIN PW (utility) ----------------
    @app.route('/reset_admin_pw')
    def reset_admin_pw():
        admin = User.query.filter_by(username="admin").first()
        if not admin:
            return "Admin user not found."

        new_pw = "admin123"
        admin.pw_hash = bcrypt.generate_password_hash(new_pw).decode("utf-8")
        db.session.commit()
        return "Admin password reset to: admin123"

    # ---------------- LOGIN ----------------
    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'POST':
            u = request.form['username']
            pw = request.form['password']
            user = User.query.filter_by(username=u).first()

            if not user:
                flash("Invalid username or password")
                return redirect(url_for('login'))

            if not user.is_approved:
                flash("Your account is pending admin approval.")
                return redirect(url_for('login'))

            if bcrypt.check_password_hash(user.pw_hash, pw):
                login_user(user)
                return redirect(url_for('index'))

            flash("Invalid username or password")

        return render_template('login.html')

    # ---------------- REGISTER ----------------
    @app.route('/register', methods=['GET', 'POST'])
    def register():
        if request.method == 'POST':
            u = request.form['username']
            pw = request.form['password']

            if User.query.filter_by(username=u).first():
                flash("Username already exists")
                return redirect(url_for('register'))

            hashed = bcrypt.generate_password_hash(pw).decode("utf-8")
            user = User(
                username=u,
                pw_hash=hashed,
                full_name=request.form.get('full_name'),
                is_approved=False
            )
            db.session.add(user)
            db.session.commit()

            flash("Registration submitted — wait for admin approval.")
            return redirect(url_for('login'))

        return render_template('register.html')

    # ---------------- LOGOUT ----------------
    @app.route('/logout')
    @login_required
    def logout():
        logout_user()
        flash("Logged out")
        return redirect(url_for('index'))

    # ---------------- CHANGE PASSWORD ----------------
    @app.route('/change_password', methods=['GET', 'POST'])
    @login_required
    def change_password():
        if request.method == 'POST':
            cur = request.form.get('current_password')
            new = request.form.get('new_password')
            conf = request.form.get('confirm_password')

            if not bcrypt.check_password_hash(current_user.pw_hash, cur):
                flash("Current password incorrect.")
                return redirect(url_for('change_password'))

            if new != conf:
                flash("New passwords do not match.")
                return redirect(url_for('change_password'))

            current_user.pw_hash = bcrypt.generate_password_hash(new).decode("utf-8")
            db.session.commit()

            flash("Password updated.")
            return redirect(url_for('index'))

        return render_template('change_password.html')

    # ---------------- ADMIN DASHBOARD ----------------
    @app.route('/admin')
    @login_required
    def admin_dashboard():
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        return render_template(
            'admin_dashboard.html',
            total_users=User.query.count(),
            pending_users=User.query.filter_by(is_approved=False).count(),
            total_sites=Site.query.count(),
            total_carcasses=Carcass.query.count(),
            total_samples=Sample.query.count(),
            recent_carcasses=Carcass.query.order_by(Carcass.datetime_found.desc()).limit(5).all(),
            recent_samples=Sample.query.order_by(Sample.collected_at.desc()).limit(5).all()
        )

    # ---------------- MANAGE USERS ----------------
    @app.route('/admin/users')
    @login_required
    def manage_users():
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        return render_template('admin_users.html', users=User.query.all())

    @app.route('/admin/user/<int:user_id>/approve')
    @login_required
    def approve_user(user_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        u = User.query.get_or_404(user_id)
        u.is_approved = True
        db.session.commit()

        flash(f"User {u.username} approved.")
        return redirect(url_for('manage_users'))

    @app.route('/admin/user/<int:user_id>/delete')
    @login_required
    def delete_user(user_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        u = User.query.get_or_404(user_id)
        if u.username == 'admin':
            flash('Cannot delete the admin account.')
            return redirect(url_for('manage_users'))
        db.session.delete(u)
        db.session.commit()
        flash(f'User {u.username} deleted.')
        return redirect(url_for('manage_users'))

    # This route WAS missing in your previous deploys; templates call it.
    @app.route('/admin/user/<int:user_id>/reset_password', methods=['POST'])
    @login_required
    def reset_user_password(user_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        u = User.query.get_or_404(user_id)
        new_pw = request.form.get('new_password')
        if not new_pw:
            flash('Password cannot be empty.')
            return redirect(url_for('manage_users'))

        u.pw_hash = bcrypt.generate_password_hash(new_pw).decode('utf-8')
        db.session.commit()
        flash(f'Password for {u.username} has been reset.')
        return redirect(url_for('manage_users'))

    # ---------------- SITES ----------------
    @app.route('/sites/new', methods=['GET', 'POST'])
    @login_required
    def new_site():
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))

        if request.method == 'POST':
            name = request.form['name']
            code = request.form['code'].upper()

            if Site.query.filter_by(code=code).first():
                flash("Site code exists already.")
                return redirect(url_for('new_site'))

            site = Site(name=name, code=code, description=request.form.get('description'))
            db.session.add(site)
            db.session.commit()

            flash("Site added.")
            return redirect(url_for('index'))

        return render_template('new_site.html')

    # ---------------- VIEW SITE ----------------
    @app.route('/site/<int:site_id>')
    @login_required
    def view_site(site_id):
        site = Site.query.get_or_404(site_id)
        carcasses = (
            Carcass.query
            .filter_by(site_id=site_id)
            .order_by(Carcass.datetime_found.desc())
            .all()
        )

        return render_template('view_site.html', site=site, carcasses=carcasses)

   # ---------------- NEW CARCASS ----------------
    @app.route('/carcass/new', methods=['GET', 'POST'])
    @login_required
    def new_carcass():
        site_id = request.args.get('site_id', type=int)

        if request.method == 'POST':
            site_id = int(request.form['site_id'])
            
            # Extract and Clean strings
            raw_species = (request.form.get('species_custom') if request.form.get('species_select') == 'Other' else request.form.get('species_select'))
            species = raw_species.strip().title() if raw_species else None
            
            raw_animal_type = request.form.get("animal_type")
            animal_type = raw_animal_type.strip().title() if raw_animal_type else None
            
            # Capture the new encounter type
            encounter_type = request.form.get('encounter_type', 'Roadkill')

            dt = request.form.get('datetime')
            dt_obj = datetime.fromisoformat(dt) if dt else ist_now()

            carcass = Carcass(
                code=generate_unique_carcass_code(),
                site_id=site_id,
                reporter_id=current_user.id,
                animal_type=animal_type,
                species=species,
                encounter_type=encounter_type,  # <-- Added this field
                datetime_found=dt_obj,
                latitude=request.form.get('latitude'),
                longitude=request.form.get('longitude'),
                notes=request.form.get('notes')
            )
            db.session.add(carcass)
            db.session.commit()

            flash("Animal encounter recorded successfully.")
            return redirect(url_for('view_carcass', carcass_id=carcass.id))

        return render_template('new_carcass.html', sites=Site.query.all(), site_id=site_id,
                               species_counts=species_counts())

    # ---------------- VIEW CARCASS ----------------
    @app.route('/carcass/<int:carcass_id>')
    def view_carcass(carcass_id):
        carcass = Carcass.query.get_or_404(carcass_id)
        return render_template('carcass.html', c=carcass)

    # ---------------- NEW SAMPLE ----------------
    @app.route('/carcass/<int:carcass_id>/sample/new', methods=['GET', 'POST'])
    @login_required
    def new_sample(carcass_id):
        c = Carcass.query.get_or_404(carcass_id)

        if request.method == 'POST':
            sample_type = (request.form.get('sample_type_custom') if request.form.get('sample_type_select') == 'Other' else request.form.get('sample_type_select'))
            collected_at_str = request.form.get('collected_at')

            collected_at = (
                datetime.fromisoformat(collected_at_str)
                if collected_at_str else ist_now()
            )

            seq = next_sequence_for_site_date(c.site.code, collected_at.strftime('%Y%m%d'))
            label = make_label(c.site.code, collected_at, seq, sample_type)
            suid = str(uuid.uuid4())
            qr_path = generate_qr_for_label(label)

            sample = Sample(
                carcass_id=carcass_id,
                uuid=suid,
                label=label,
                sample_type=sample_type,
                collected_by=current_user.username,
                collected_at=collected_at,
                storage=request.form.get('storage'),
                notes=request.form.get('notes'),
                qr_path=qr_path
            )
            db.session.add(sample)
            db.session.commit()

            flash(f"Sample {label} created.")

            # handle multiple submit buttons from the form
            if request.form.get("action") == "add_another":
                return redirect(url_for('new_sample', carcass_id=carcass_id))

            return redirect(url_for('view_carcass', carcass_id=carcass_id))

        return render_template('new_sample.html', c=c)

    # ---------------- VIEW SAMPLE ----------------
    # <-- THIS ROUTE WAS MISSING IN YOUR DEPLOY; templates expect it.
    @app.route('/sample/<int:sample_id>')
    @login_required
    def view_sample(sample_id):
        sample = Sample.query.get_or_404(sample_id)
        return render_template('sample.html', s=sample)

    # ---------------- EXPORT ----------------
    @app.route('/samples/export')
    @login_required
    def export_samples():
        samples = Sample.query.all()

        si = StringIO()
        cw = csv.writer(si)

        cw.writerow([
            'label', 'uuid', 'sample_type', 'collected_by', 'collected_at_IST',
            'storage', 'notes', 'encounter_id', 'encounter_code', 'encounter_type',
            'site_code', 'species', 'latitude', 'longitude'
        ])

        for s in samples:
            e = s.carcass
            cw.writerow([
                s.label,
                s.uuid,
                s.sample_type,
                s.collected_by,
                s.collected_at.strftime('%Y-%m-%d %H:%M:%S') + ' IST' if s.collected_at else '',
                s.storage,
                s.notes,
                s.carcass_id,
                e.code if e else '',
                e.encounter_type if e else '',
                e.site.code if e and e.site else '',
                e.species if e else '',
                e.latitude if e and e.latitude is not None else '',
                e.longitude if e and e.longitude is not None else ''
            ])

        output = BytesIO(si.getvalue().encode('utf-8'))
        output.seek(0)

        filename = f"samples_{ist_now().strftime('%Y%m%d_%H%M')}.csv"
        return send_file(output, mimetype='text/csv', as_attachment=True, download_name=filename)

    @app.route('/encounters/export')
    @login_required
    def export_encounters():
        """One row per encounter (roadkill or live animal) with GPS coordinates."""
        encounters = Carcass.query.order_by(Carcass.datetime_found).all()

        si = StringIO()
        cw = csv.writer(si)

        cw.writerow([
            'encounter_id', 'encounter_code', 'encounter_type', 'animal_type', 'species',
            'site_code', 'site_name', 'datetime_found_IST', 'latitude', 'longitude',
            'reporter', 'sample_count', 'sample_labels', 'notes'
        ])

        for e in encounters:
            cw.writerow([
                e.id,
                e.code,
                e.encounter_type,
                e.animal_type,
                e.species,
                e.site.code if e.site else '',
                e.site.name if e.site else '',
                e.datetime_found.strftime('%Y-%m-%d %H:%M:%S') + ' IST' if e.datetime_found else '',
                e.latitude if e.latitude is not None else '',
                e.longitude if e.longitude is not None else '',
                e.reporter.username if e.reporter else '',
                len(e.samples),
                '; '.join(s.label for s in e.samples),
                e.notes
            ])

        output = BytesIO(si.getvalue().encode('utf-8'))
        output.seek(0)

        filename = f"encounters_{ist_now().strftime('%Y%m%d_%H%M')}.csv"
        return send_file(output, mimetype='text/csv', as_attachment=True, download_name=filename)

    # ---------------- REVERSE SEARCH BY SUFFIX ----------------
    @app.route('/search_sample')
    @login_required
    def search_sample_suffix():
        suffix = request.args.get('suffix', '').strip()
        
        if not suffix:
            flash("Please provide a 4-character sample label suffix.")
            return redirect(url_for('index'))
            
        if len(suffix) != 4:
            flash("The suffix must be exactly 4 characters long.")
            return redirect(url_for('index'))
            
        carcasses = get_carcasses_by_label_suffix(suffix)
        
        if not carcasses:
            flash(f"No carcass found matching sample suffix: {suffix.upper()}")
            return redirect(url_for('index'))
            
        # Optimization: If exactly one matching carcass is found, go straight to it
        if len(carcasses) == 1:
            return redirect(url_for('view_carcass', carcass_id=carcasses[0].id))
            
        # In case of rare randomized collisions, display matching results on the dashboard
        return render_template('index.html', sites=Site.query.all(), custom_results=carcasses)


    # ==========================================
    #  EDIT & DELETE ROUTES (Admin Only)
    # ==========================================

    @app.route('/site/<int:site_id>/edit', methods=['GET', 'POST'])
    @login_required
    def edit_site(site_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('view_site', site_id=site_id))
        site = Site.query.get_or_404(site_id)
        if request.method == 'POST':
            site.name = request.form.get('name')
            site.description = request.form.get('description')
            db.session.commit()
            flash(f"Site {site.code} updated.")
            return redirect(url_for('view_site', site_id=site.id))
        return render_template('edit_site.html', site=site)

    @app.route('/site/<int:site_id>/delete', methods=['POST'])
    @login_required
    def delete_site(site_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))
        site = Site.query.get_or_404(site_id)
        if Carcass.query.filter_by(site_id=site.id).first():
            flash("Cannot delete site: It contains carcass records. Delete them first.")
            return redirect(url_for('view_site', site_id=site_id))
        db.session.delete(site)
        db.session.commit()
        flash(f"Site {site.name} deleted.")
        return redirect(url_for('index'))

    @app.route('/carcass/<int:carcass_id>/edit', methods=['GET', 'POST'])
    @login_required
    def edit_carcass(carcass_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('view_carcass', carcass_id=carcass_id))
            
        c = Carcass.query.get_or_404(carcass_id)
        
        if request.method == 'POST':
            # Extract and Clean Species
            raw_species = (request.form.get('species_custom') if request.form.get('species_select') == 'Other' else request.form.get('species_select'))
            c.species = raw_species.strip().title() if raw_species else None
            
            # Update the encounter type
            c.encounter_type = request.form.get('encounter_type')
            
            c.notes = request.form.get('notes')
            lat = request.form.get('latitude')
            lon = request.form.get('longitude')
            if lat and lon:
                c.latitude = lat
                c.longitude = lon
                
            db.session.commit()
            flash(f"Record {c.code} updated.") 
            return redirect(url_for('view_carcass', carcass_id=c.id))
            
        return render_template('edit_carcass.html', c=c, species_counts=species_counts())
    @app.route('/carcass/<int:carcass_id>/delete', methods=['POST'])
    @login_required
    def delete_carcass(carcass_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))
        c = Carcass.query.get_or_404(carcass_id)
        site_id = c.site_id
        if c.samples:
            flash("Cannot delete carcass: It has samples recorded. Delete samples first.")
            return redirect(url_for('view_carcass', carcass_id=carcass_id))
        db.session.delete(c)
        db.session.commit()
        flash(f"Carcass {c.code} deleted.")
        return redirect(url_for('view_site', site_id=site_id))

    @app.route('/sample/<int:sample_id>/edit', methods=['GET', 'POST'])
    @login_required
    def edit_sample(sample_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('view_sample', sample_id=sample_id))
            
        s = Sample.query.get_or_404(sample_id)
        
        if request.method == 'POST':
            raw_sample_type = (request.form.get('sample_type_custom') if request.form.get('sample_type_select') == 'Other' else request.form.get('sample_type_select'))
            s.sample_type = raw_sample_type.strip().title() if raw_sample_type else None
            
            s.storage = request.form.get('storage')
            s.notes = request.form.get('notes')
            
            # --- SAVE NEW RESULTS FIELDS ---
            s.status = request.form.get('status')
            s.processing_result = request.form.get('processing_result')
            
            db.session.commit()
            flash(f"Sample {s.label} updated.")
            return redirect(url_for('view_sample', sample_id=s.id))
            
        return render_template('edit_sample.html', s=s)
    @app.route('/sample/<int:sample_id>/delete', methods=['POST'])
    @login_required
    def delete_sample(sample_id):
        if not is_admin():
            flash("Admin access required.")
            return redirect(url_for('index'))
        s = Sample.query.get_or_404(sample_id)
        carcass_id = s.carcass_id
        db.session.delete(s)
        db.session.commit()
        flash(f"Sample {s.label} deleted.")
        return redirect(url_for('view_carcass', carcass_id=carcass_id))



    # ---------------- MAP VIEW ----------------
    # ---------------- MAP VIEW ----------------
    @app.route('/map')
    def map_view():
        # 1. Get mappable carcasses for the map
        carcasses = Carcass.query.filter(
            Carcass.latitude.isnot(None), 
            Carcass.longitude.isnot(None)
        ).all()

        # 2. Get FULL unique lists for the dropdowns
        all_sites = sorted({s.code for s in Site.query.all()})
        
        # Use simple distinct queries
        all_species = [r[0] for r in db.session.query(Carcass.species).distinct().filter(Carcass.species.isnot(None)).all()]
        all_types = [r[0] for r in db.session.query(Carcass.animal_type).distinct().filter(Carcass.animal_type.isnot(None)).all()]
        
        all_species.sort()
        all_types.sort()

        return render_template('map.html', 
                               carcasses=carcasses, 
                               all_sites=all_sites, 
                               all_species=all_species, 
                               all_types=all_types)


# ========================
# GUNICORN ENTRYPOINT
# ========================

app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
