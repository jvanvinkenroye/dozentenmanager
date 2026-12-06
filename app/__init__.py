"""
Flask application factory for Dozentenmanager.

This module creates and configures the Flask application instance using
the application factory pattern for better testability and flexibility.
"""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask
from flask_limiter import Limiter
from flask_login import LoginManager, login_required
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect

from config import get_config

# Create Flask-SQLAlchemy instance
db = SQLAlchemy()

# Initialize Flask-Migrate
migrate = Migrate()

# CSRF Protection
csrf = CSRFProtect()

# Login Manager
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = (
    "Bitte melden Sie sich an, um auf diese Seite zuzugreifen."
)
login_manager.login_message_category = "warning"

# Rate Limiter (initialized in create_app)
limiter: Limiter | None = None


def create_app(config_name: str | None = None) -> Flask:
    """
    Create and configure the Flask application.

    Args:
        config_name: Name of configuration to use (development, testing, production)
                    If None, uses FLASK_ENV environment variable or 'development'

    Returns:
        Configured Flask application instance
    """
    app = Flask(__name__)

    # Load configuration
    if config_name is None:
        config_name = os.environ.get("FLASK_ENV", "development")

    app.config.from_object(get_config(config_name))

    # Behind a reverse proxy remote_addr is always the proxy, so the rate
    # limiter would put every client into one bucket. Trust X-Forwarded-*
    # only for the configured number of proxy hops (0 = not behind a proxy,
    # headers are ignored and cannot be spoofed).
    proxy_hops = int(os.environ.get("PROXY_FIX_HOPS", "0"))
    if proxy_hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app, x_for=proxy_hops, x_proto=proxy_hops, x_host=proxy_hops
        )

    # Initialize CSRF protection
    csrf.init_app(app)

    # Initialize rate limiter
    global limiter
    from flask_limiter.util import get_remote_address

    limiter = Limiter(
        key_func=get_remote_address,
        default_limits=[],  # No default limits; apply per-route
        storage_uri="memory://",
        enabled=not app.config.get("TESTING"),
    )
    limiter.init_app(app)

    # Initialize Login Manager
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        from app.models.user import User

        try:
            return db.session.get(User, int(user_id))
        except (ValueError, TypeError):
            return None

    # Initialize database
    init_db(app)

    # Setup logging
    setup_logging(app)

    # Register blueprints
    register_blueprints(app)

    # Create upload directory if it doesn't exist
    upload_folder = Path(app.config["UPLOAD_FOLDER"])
    upload_folder.mkdir(parents=True, exist_ok=True)

    # Register error handlers
    register_error_handlers(app)

    # Add context processors
    register_context_processors(app)

    app.logger.info(f"Dozentenmanager startup - Environment: {config_name}")

    return app


def init_db(app: Flask) -> None:
    """
    Initialize database connection and session.

    Args:
        app: Flask application instance
    """
    # Initialize Flask-SQLAlchemy
    db.init_app(app)

    # Initialize Flask-Migrate
    migrate.init_app(app, db)

    # Import models here to avoid circular imports
    from app import models  # noqa: F401

    # Create tables if they don't exist (in development/testing)
    # with app.app_context():
    #     if app.config["DEBUG"] or app.config["TESTING"]:
    #         db.create_all()


def setup_logging(app: Flask) -> None:
    """
    Configure application logging.

    Args:
        app: Flask application instance
    """
    if not app.debug and not app.testing:
        # Create logs directory if it doesn't exist
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)

        # File handler with rotation
        file_handler = RotatingFileHandler(
            app.config["LOG_FILE"],
            maxBytes=app.config["LOG_MAX_BYTES"],
            backupCount=app.config["LOG_BACKUP_COUNT"],
        )

        # Set format
        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]"
            )
        )

        # Set level from config
        log_level = getattr(logging, app.config["LOG_LEVEL"].upper(), logging.INFO)
        file_handler.setLevel(log_level)

        app.logger.addHandler(file_handler)
        app.logger.setLevel(log_level)

        app.logger.info("Dozentenmanager logging initialized")


def register_blueprints(app: Flask) -> None:
    """
    Register Flask blueprints for different routes.

    Args:
        app: Flask application instance
    """
    # Import blueprints here to avoid circular imports
    from app.routes.admin import bp as admin_bp
    from app.routes.api import bp as api_bp
    from app.routes.auth import bp as auth_bp
    from app.routes.backup import bp as backup_bp
    from app.routes.course import bp as course_bp
    from app.routes.document import bp as document_bp
    from app.routes.enrollment import bp as enrollment_bp
    from app.routes.exam import bp as exam_bp
    from app.routes.grade import bp as grade_bp
    from app.routes.statistics import bp as statistics_bp
    from app.routes.student import bp as student_bp
    from app.routes.university import bp as university_bp

    # Register blueprints
    app.register_blueprint(admin_bp)
    csrf.exempt(api_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(backup_bp)
    app.register_blueprint(course_bp)
    app.register_blueprint(document_bp)
    app.register_blueprint(enrollment_bp)
    app.register_blueprint(exam_bp)
    app.register_blueprint(grade_bp)
    app.register_blueprint(statistics_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(university_bp)

    # Register index route
    @app.route("/")
    @login_required
    def index():
        """
        Render the home page with dashboard statistics.

        Returns:
            Rendered home template with statistics
        """
        from flask import render_template

        from app.models import Course, Enrollment, Student, University

        # Get statistics from database
        stats = {
            "universities": University.query.count(),
            "students": Student.query.count(),
            "courses": Course.query.count(),
            "enrollments": Enrollment.query.filter_by(status="active").count(),
        }

        return render_template("home.html", stats=stats)


def register_error_handlers(app: Flask) -> None:
    """
    Register error handlers for common HTTP errors.

    Args:
        app: Flask application instance
    """
    from flask import flash, redirect, render_template, request, url_for

    @app.errorhandler(404)
    def not_found_error(error):
        """Handle 404 Not Found errors."""
        return render_template("errors/404.html"), 404

    @app.errorhandler(405)
    def method_not_allowed_error(error):
        """Handle 405 Method Not Allowed errors."""
        return render_template("errors/405.html"), 405

    @app.errorhandler(413)
    def request_entity_too_large(error):
        """Handle 413 Request Entity Too Large errors."""
        flash("Datei zu groß. Maximum ist 50 MB.", "error")
        return redirect(request.referrer or url_for("index"))

    @app.errorhandler(500)
    def internal_error(error):
        """Handle 500 Internal Server errors."""
        db.session.rollback()
        app.logger.error(f"Internal server error: {error}")
        return render_template("errors/500.html"), 500


def _seed_admin_user(app: Flask) -> None:
    """Create an admin user from environment variables if configured and not yet present."""
    username = app.config.get("ADMIN_USERNAME")
    password = app.config.get("ADMIN_PASSWORD")

    if not username or not password:
        return

    email = app.config.get("ADMIN_EMAIL") or f"{username}@localhost"

    with app.app_context():
        from app.models.user import User

        existing = db.session.query(User).filter_by(username=username).first()
        if existing:
            app.logger.info("Admin user '%s' already exists, skipping seed.", username)
            return

        user = User(username=username, email=email, role="admin")
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        app.logger.info("Admin user '%s' created from environment variables.", username)


def register_context_processors(app: Flask) -> None:
    """
    Register template context processors.

    Args:
        app: Flask application instance
    """

    @app.context_processor
    def utility_processor():
        """Make utility functions available in templates."""
        return {}
