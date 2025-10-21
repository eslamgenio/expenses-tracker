from flask import Flask, render_template, request, jsonify, send_file, Response, session, g
from flask_cors import CORS
from models import db, Expense, Budget, RecurringExpense, User
from datetime import datetime, timedelta
from sqlalchemy import extract, func, and_
from flask_login import LoginManager, login_required, current_user
from flask_babel import Babel, gettext
import csv
import io
from dateutil.relativedelta import relativedelta
import os
import reports

app = Flask(__name__)
CORS(app, supports_credentials=True)
# Babel configuration for internationalization
from flask import redirect

# Enforce HTTPS in production
@app.before_request
def enforce_https_in_production():
    if not app.debug and not request.is_secure:
        url = request.url.replace("http://", "https://", 1)
        return redirect(url, code=301)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///expenses.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')

# Babel configuration for internationalization
app.config['BABEL_DEFAULT_LOCALE'] = 'en'
app.config['BABEL_SUPPORTED_LOCALES'] = ['en', 'ar']
app.config['BABEL_TRANSLATION_DIRECTORIES'] = 'translations'

db.init_app(app)

# Initialize Babel
babel = Babel(app)


def get_locale():
    """Determine the best language to use for the request"""
    # 1. Check if user is logged in and has a language preference
    if current_user.is_authenticated and hasattr(current_user, 'language') and current_user.language:
        return current_user.language

    # 2. Check session for language preference
    if 'language' in session:
        return session['language']

    # 3. Check request headers for language preference
    return request.accept_languages.best_match(app.config['BABEL_SUPPORTED_LOCALES']) or app.config['BABEL_DEFAULT_LOCALE']


# Set locale selector for Babel
babel.init_app(app, locale_selector=get_locale)

# Flask-Login configuration
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'auth.login'


@login_manager.user_loader
def load_user(user_id):
    """Load user by ID for Flask-Login"""
    return User.query.get(int(user_id))


@login_manager.unauthorized_handler
def unauthorized():
    """Return JSON response for unauthorized API requests"""
    return jsonify({'error': 'Authentication required'}), 401


# Register authentication blueprint
from auth import auth_bp
app.register_blueprint(auth_bp)

# Register admin blueprint
from admin_bp import admin_bp
app.register_blueprint(admin_bp)

# Register CLI commands
from cli import register_commands
register_commands(app)

# Create database tables
with app.app_context():
    db.create_all()

@app.route('/login')
def login_page():
    """Render the login page"""
    return render_template('login.html')


@app.route('/profile')
@login_required
def profile_page():
    """Render the profile page"""
    return render_template('profile.html')


@app.route('/')
def index():
    """Render the main page - requires authentication"""
    from flask_login import current_user
    if not current_user.is_authenticated:
        return render_template('login.html')
    return render_template('index.html')

@app.route('/api/expenses', methods=['GET'])
@login_required
def get_expenses():
    """Get all expenses or filter by date range"""
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')

    # Filter by current user
    query = Expense.query.filter_by(user_id=current_user.id)

    if start_date:
        start = datetime.strptime(start_date, '%Y-%m-%d')
        query = query.filter(Expense.date >= start)

    if end_date:
        end = datetime.strptime(end_date, '%Y-%m-%d')
        query = query.filter(Expense.date <= end)

    expenses = query.order_by(Expense.date.desc()).all()
    return jsonify([expense.to_dict() for expense in expenses])

@app.route('/api/expenses', methods=['POST'])
@login_required
def add_expense():
    """Add a new expense"""
    data = request.get_json()

    try:
        expense = Expense(
            user_id=current_user.id,
            description=data['description'],
            amount=float(data['amount']),
            category=data['category'],
            date=datetime.strptime(data['date'], '%Y-%m-%d')
        )
        db.session.add(expense)
        db.session.commit()
        return jsonify(expense.to_dict()), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/expenses/<int:expense_id>', methods=['PUT'])
@login_required
def update_expense(expense_id):
    """Update an existing expense"""
    expense = Expense.query.filter_by(id=expense_id, user_id=current_user.id).first_or_404()
    data = request.get_json()

    try:
        expense.description = data.get('description', expense.description)
        expense.amount = float(data.get('amount', expense.amount))
        expense.category = data.get('category', expense.category)
        if 'date' in data:
            expense.date = datetime.strptime(data['date'], '%Y-%m-%d')

        db.session.commit()
        return jsonify(expense.to_dict())
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/expenses/<int:expense_id>', methods=['DELETE'])
@login_required
def delete_expense(expense_id):
    """Delete an expense"""
    expense = Expense.query.filter_by(id=expense_id, user_id=current_user.id).first_or_404()

    try:
        db.session.delete(expense)
        db.session.commit()
        return jsonify({'message': 'Expense deleted successfully'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/stats', methods=['GET'])
@login_required
def get_stats():
    """Get statistics about expenses"""
    # Total expenses for current user
    total = db.session.query(func.sum(Expense.amount)).filter(
        Expense.user_id == current_user.id
    ).scalar() or 0

    # Count of expenses for current user
    count = Expense.query.filter_by(user_id=current_user.id).count()

    # Expenses by category for current user
    by_category = db.session.query(
        Expense.category,
        func.sum(Expense.amount).label('total')
    ).filter(
        Expense.user_id == current_user.id
    ).group_by(Expense.category).all()

    category_stats = {cat: float(total) for cat, total in by_category}

    # Monthly expenses (current year) for current user
    current_year = datetime.now().year
    monthly = db.session.query(
        extract('month', Expense.date).label('month'),
        func.sum(Expense.amount).label('total')
    ).filter(
        and_(
            extract('year', Expense.date) == current_year,
            Expense.user_id == current_user.id
        )
    ).group_by('month').all()

    monthly_stats = {int(month): float(total) for month, total in monthly}

    return jsonify({
        'total': float(total),
        'count': count,
        'by_category': category_stats,
        'monthly': monthly_stats
    })

@app.route('/api/export/csv', methods=['GET'])
@login_required
def export_csv():
    """Export all expenses to CSV file"""
    try:
        # Get all expenses for current user ordered by date
        expenses = Expense.query.filter_by(user_id=current_user.id).order_by(Expense.date.desc()).all()

        # Create CSV in memory
        output = io.StringIO()
        writer = csv.writer(output)

        # Write header
        writer.writerow(['ID', 'Description', 'Amount', 'Category', 'Date', 'Created At'])

        # Write expense data
        for expense in expenses:
            writer.writerow([
                expense.id,
                expense.description,
                expense.amount,
                expense.category,
                expense.date.strftime('%Y-%m-%d'),
                expense.created_at.strftime('%Y-%m-%d %H:%M:%S')
            ])

        # Prepare response
        output.seek(0)
        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={
                'Content-Disposition': f'attachment; filename=expenses_export_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
            }
        )
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/import/csv', methods=['POST'])
@login_required
def import_csv():
    """Import expenses from CSV file"""
    try:
        if 'file' not in request.files:
            return jsonify({'error': 'No file provided'}), 400

        file = request.files['file']

        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400

        if not file.filename.endswith('.csv'):
            return jsonify({'error': 'File must be a CSV'}), 400

        # Read CSV file
        stream = io.StringIO(file.stream.read().decode("UTF-8"), newline=None)
        csv_reader = csv.DictReader(stream)

        imported_count = 0
        errors = []

        for row_num, row in enumerate(csv_reader, start=2):
            try:
                # Skip if row already exists by ID (if ID is provided)
                if 'ID' in row and row['ID']:
                    existing = Expense.query.get(int(row['ID']))
                    if existing:
                        continue

                # Create new expense (without ID to auto-generate)
                expense = Expense(
                    user_id=current_user.id,
                    description=row['Description'],
                    amount=float(row['Amount']),
                    category=row['Category'],
                    date=datetime.strptime(row['Date'], '%Y-%m-%d')
                )
                db.session.add(expense)
                imported_count += 1

            except Exception as e:
                errors.append(f"Row {row_num}: {str(e)}")

        # Commit all changes
        db.session.commit()

        response = {
            'success': True,
            'imported': imported_count,
            'message': f'Successfully imported {imported_count} expenses'
        }

        if errors:
            response['errors'] = errors
            response['message'] += f' ({len(errors)} errors)'

        return jsonify(response), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

# Budget API Endpoints

@app.route('/api/budgets', methods=['GET'])
@login_required
def get_budgets():
    """Get all budgets or filter by month/year"""
    month = request.args.get('month', type=int)
    year = request.args.get('year', type=int)

    # Filter by current user
    query = Budget.query.filter_by(user_id=current_user.id)

    if month:
        query = query.filter(Budget.month == month)
    if year:
        query = query.filter(Budget.year == year)

    budgets = query.all()
    return jsonify([budget.to_dict() for budget in budgets])

@app.route('/api/budgets', methods=['POST'])
@login_required
def add_budget():
    """Add a new budget or update existing one for category/month/year"""
    data = request.get_json()

    try:
        category = data['category']
        amount = float(data['amount'])
        month = int(data.get('month', datetime.now().month))
        year = int(data.get('year', datetime.now().year))

        # Check if budget already exists for this user/category/month/year
        existing = Budget.query.filter_by(
            user_id=current_user.id,
            category=category,
            month=month,
            year=year
        ).first()

        if existing:
            # Update existing budget
            existing.amount = amount
            existing.updated_at = datetime.utcnow()
            db.session.commit()
            return jsonify(existing.to_dict()), 200
        else:
            # Create new budget
            budget = Budget(
                user_id=current_user.id,
                category=category,
                amount=amount,
                month=month,
                year=year
            )
            db.session.add(budget)
            db.session.commit()
            return jsonify(budget.to_dict()), 201

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/budgets/<int:budget_id>', methods=['PUT'])
@login_required
def update_budget(budget_id):
    """Update an existing budget"""
    budget = Budget.query.filter_by(id=budget_id, user_id=current_user.id).first_or_404()
    data = request.get_json()

    try:
        budget.amount = float(data.get('amount', budget.amount))
        budget.updated_at = datetime.utcnow()
        db.session.commit()
        return jsonify(budget.to_dict())
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/budgets/<int:budget_id>', methods=['DELETE'])
@login_required
def delete_budget(budget_id):
    """Delete a budget"""
    budget = Budget.query.filter_by(id=budget_id, user_id=current_user.id).first_or_404()

    try:
        db.session.delete(budget)
        db.session.commit()
        return jsonify({'message': 'Budget deleted successfully'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/budget-status', methods=['GET'])
@login_required
def get_budget_status():
    """Get budget status with spending for current month"""
    month = request.args.get('month', datetime.now().month, type=int)
    year = request.args.get('year', datetime.now().year, type=int)

    # Get all budgets for the month for current user
    budgets = Budget.query.filter_by(user_id=current_user.id, month=month, year=year).all()

    # Get expenses for the month grouped by category for current user
    expenses = db.session.query(
        Expense.category,
        func.sum(Expense.amount).label('spent')
    ).filter(
        and_(
            extract('month', Expense.date) == month,
            extract('year', Expense.date) == year,
            Expense.user_id == current_user.id
        )
    ).group_by(Expense.category).all()

    # Create spending dict
    spending = {cat: float(spent) for cat, spent in expenses}

    # Build budget status
    budget_status = []
    for budget in budgets:
        spent = spending.get(budget.category, 0.0)
        remaining = budget.amount - spent
        percentage = (spent / budget.amount * 100) if budget.amount > 0 else 0

        # Determine status
        if percentage >= 100:
            status = 'exceeded'
        elif percentage >= 90:
            status = 'critical'
        elif percentage >= 70:
            status = 'warning'
        else:
            status = 'good'

        budget_status.append({
            'id': budget.id,
            'category': budget.category,
            'budget': budget.amount,
            'spent': spent,
            'remaining': remaining,
            'percentage': round(percentage, 1),
            'status': status
        })

    # Sort by percentage descending
    budget_status.sort(key=lambda x: x['percentage'], reverse=True)

    return jsonify({
        'month': month,
        'year': year,
        'budgets': budget_status
    })

# Recurring Expenses API Endpoints

def calculate_next_due_date(current_date, frequency):
    """Calculate the next due date based on frequency"""
    if frequency == 'daily':
        return current_date + timedelta(days=1)
    elif frequency == 'weekly':
        return current_date + timedelta(weeks=1)
    elif frequency == 'monthly':
        return current_date + relativedelta(months=1)
    elif frequency == 'yearly':
        return current_date + relativedelta(years=1)
    return current_date

@app.route('/api/recurring-expenses', methods=['GET'])
@login_required
def get_recurring_expenses():
    """Get all recurring expenses"""
    recurring = RecurringExpense.query.filter_by(user_id=current_user.id).all()
    return jsonify([r.to_dict() for r in recurring])

@app.route('/api/recurring-expenses', methods=['POST'])
@login_required
def add_recurring_expense():
    """Add a new recurring expense"""
    data = request.get_json()

    try:
        start_date = datetime.strptime(data['start_date'], '%Y-%m-%d')
        end_date = datetime.strptime(data['end_date'], '%Y-%m-%d') if data.get('end_date') else None

        recurring = RecurringExpense(
            user_id=current_user.id,
            description=data['description'],
            amount=float(data['amount']),
            category=data['category'],
            frequency=data['frequency'],
            start_date=start_date,
            next_due_date=start_date,
            end_date=end_date,
            is_active=True
        )
        db.session.add(recurring)
        db.session.commit()
        return jsonify(recurring.to_dict()), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/recurring-expenses/<int:recurring_id>', methods=['PUT'])
@login_required
def update_recurring_expense(recurring_id):
    """Update an existing recurring expense"""
    recurring = RecurringExpense.query.filter_by(id=recurring_id, user_id=current_user.id).first_or_404()
    data = request.get_json()

    try:
        recurring.description = data.get('description', recurring.description)
        recurring.amount = float(data.get('amount', recurring.amount))
        recurring.category = data.get('category', recurring.category)
        recurring.frequency = data.get('frequency', recurring.frequency)

        if 'start_date' in data:
            recurring.start_date = datetime.strptime(data['start_date'], '%Y-%m-%d')
        if 'end_date' in data:
            recurring.end_date = datetime.strptime(data['end_date'], '%Y-%m-%d') if data['end_date'] else None
        if 'is_active' in data:
            recurring.is_active = data['is_active']

        recurring.updated_at = datetime.utcnow()
        db.session.commit()
        return jsonify(recurring.to_dict())
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/recurring-expenses/<int:recurring_id>', methods=['DELETE'])
@login_required
def delete_recurring_expense(recurring_id):
    """Delete a recurring expense"""
    recurring = RecurringExpense.query.filter_by(id=recurring_id, user_id=current_user.id).first_or_404()

    try:
        db.session.delete(recurring)
        db.session.commit()
        return jsonify({'message': 'Recurring expense deleted successfully'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/recurring-expenses/<int:recurring_id>/generate', methods=['POST'])
@login_required
def generate_expense_from_recurring(recurring_id):
    """Generate an expense from a recurring expense template"""
    recurring = RecurringExpense.query.filter_by(id=recurring_id, user_id=current_user.id).first_or_404()

    try:
        # Create expense from recurring template
        expense = Expense(
            user_id=current_user.id,
            description=recurring.description,
            amount=recurring.amount,
            category=recurring.category,
            date=recurring.next_due_date
        )
        db.session.add(expense)

        # Update next due date
        recurring.next_due_date = calculate_next_due_date(recurring.next_due_date, recurring.frequency)
        recurring.updated_at = datetime.utcnow()

        # Check if recurring should be deactivated (past end date)
        if recurring.end_date and recurring.next_due_date > recurring.end_date:
            recurring.is_active = False

        db.session.commit()
        return jsonify({
            'expense': expense.to_dict(),
            'recurring': recurring.to_dict()
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/recurring-expenses/process', methods=['POST'])
@login_required
def process_recurring_expenses():
    """Process all due recurring expenses"""
    try:
        today = datetime.now().date()
        due_recurring = RecurringExpense.query.filter(
            RecurringExpense.user_id == current_user.id,
            RecurringExpense.is_active == True,
            RecurringExpense.next_due_date <= today
        ).all()

        generated_count = 0
        for recurring in due_recurring:
            # Create expense
            expense = Expense(
                user_id=current_user.id,
                description=recurring.description,
                amount=recurring.amount,
                category=recurring.category,
                date=recurring.next_due_date
            )
            db.session.add(expense)

            # Update next due date
            recurring.next_due_date = calculate_next_due_date(recurring.next_due_date, recurring.frequency)
            recurring.updated_at = datetime.utcnow()

            # Check if recurring should be deactivated
            if recurring.end_date and recurring.next_due_date > recurring.end_date:
                recurring.is_active = False

            generated_count += 1

        db.session.commit()
        return jsonify({
            'success': True,
            'generated': generated_count,
            'message': f'Successfully generated {generated_count} expenses'
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400

@app.route('/api/recurring-expenses/upcoming', methods=['GET'])
@login_required
def get_upcoming_recurring():
    """Get upcoming recurring expenses for the next 30 days"""
    try:
        today = datetime.now().date()
        next_30_days = today + timedelta(days=30)

        upcoming = RecurringExpense.query.filter(
            RecurringExpense.user_id == current_user.id,
            RecurringExpense.is_active == True,
            RecurringExpense.next_due_date <= next_30_days
        ).order_by(RecurringExpense.next_due_date).all()

        return jsonify([r.to_dict() for r in upcoming])
    except Exception as e:
        return jsonify({'error': str(e)}), 400

# User Profile API Endpoints

@app.route('/api/user/profile', methods=['PUT'])
@login_required
def update_profile():
    """Update current user's profile"""
    data = request.get_json()

    try:
        if 'display_name' in data:
            current_user.display_name = data['display_name']
            current_user.updated_at = datetime.utcnow()
            db.session.commit()

        return jsonify(current_user.to_dict()), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@app.route('/api/user/password', methods=['PUT'])
@login_required
def change_password():
    """Change current user's password"""
    data = request.get_json()

    try:
        current_password = data.get('current_password')
        new_password = data.get('new_password')

        if not current_password or not new_password:
            return jsonify({'error': 'Both current and new password are required'}), 400

        # Verify current password
        if not current_user.check_password(current_password):
            return jsonify({'error': 'Current password is incorrect'}), 400

        # Update password
        current_user.set_password(new_password)
        current_user.updated_at = datetime.utcnow()
        db.session.commit()

        return jsonify({'message': 'Password changed successfully'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 400


@app.route('/api/user/export', methods=['GET'])
@login_required
def export_user_data():
    """Export all user data as a ZIP file with CSV files"""
    import zipfile
    import tempfile

    try:
        # Create a temporary file for the ZIP
        temp_zip = tempfile.NamedTemporaryFile(delete=False, suffix='.zip')
        zip_path = temp_zip.name
        temp_zip.close()

        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            # Export expenses
            expenses = Expense.query.filter_by(user_id=current_user.id).order_by(Expense.date.desc()).all()
            if expenses:
                expenses_csv = io.StringIO()
                writer = csv.writer(expenses_csv)
                writer.writerow(['ID', 'Description', 'Amount', 'Category', 'Date', 'Created At'])
                for expense in expenses:
                    writer.writerow([
                        expense.id,
                        expense.description,
                        expense.amount,
                        expense.category,
                        expense.date.strftime('%Y-%m-%d'),
                        expense.created_at.strftime('%Y-%m-%d %H:%M:%S')
                    ])
                zipf.writestr('expenses.csv', expenses_csv.getvalue())

            # Export budgets
            budgets = Budget.query.filter_by(user_id=current_user.id).order_by(Budget.year.desc(), Budget.month.desc()).all()
            if budgets:
                budgets_csv = io.StringIO()
                writer = csv.writer(budgets_csv)
                writer.writerow(['ID', 'Category', 'Amount', 'Month', 'Year', 'Created At', 'Updated At'])
                for budget in budgets:
                    writer.writerow([
                        budget.id,
                        budget.category,
                        budget.amount,
                        budget.month,
                        budget.year,
                        budget.created_at.strftime('%Y-%m-%d %H:%M:%S'),
                        budget.updated_at.strftime('%Y-%m-%d %H:%M:%S') if budget.updated_at else ''
                    ])
                zipf.writestr('budgets.csv', budgets_csv.getvalue())

            # Export recurring expenses
            recurring = RecurringExpense.query.filter_by(user_id=current_user.id).all()
            if recurring:
                recurring_csv = io.StringIO()
                writer = csv.writer(recurring_csv)
                writer.writerow(['ID', 'Description', 'Amount', 'Category', 'Frequency', 'Start Date', 'Next Due Date', 'End Date', 'Is Active', 'Created At', 'Updated At'])
                for rec in recurring:
                    writer.writerow([
                        rec.id,
                        rec.description,
                        rec.amount,
                        rec.category,
                        rec.frequency,
                        rec.start_date.strftime('%Y-%m-%d'),
                        rec.next_due_date.strftime('%Y-%m-%d'),
                        rec.end_date.strftime('%Y-%m-%d') if rec.end_date else '',
                        rec.is_active,
                        rec.created_at.strftime('%Y-%m-%d %H:%M:%S'),
                        rec.updated_at.strftime('%Y-%m-%d %H:%M:%S') if rec.updated_at else ''
                    ])
                zipf.writestr('recurring_expenses.csv', recurring_csv.getvalue())

        # Send the file
        response = send_file(
            zip_path,
            mimetype='application/zip',
            as_attachment=True,
            download_name=f'expense_tracker_data_{datetime.now().strftime("%Y%m%d_%H%M%S")}.zip'
        )

        # Schedule cleanup of temp file
        @response.call_on_close
        def cleanup():
            try:
                os.unlink(zip_path)
            except Exception:
                pass

        return response

    except Exception as e:
        # Clean up on error
        try:
            if 'zip_path' in locals():
                os.unlink(zip_path)
        except Exception:
            pass
        return jsonify({'error': str(e)}), 400

# Analytics API Endpoints

@app.route('/api/analytics/comparison', methods=['GET'])
@login_required
def get_period_comparison():
    """Compare spending between two date ranges"""
    try:
        # Period 1 params
        period1_start = request.args.get('period1_start')
        period1_end = request.args.get('period1_end')

        # Period 2 params
        period2_start = request.args.get('period2_start')
        period2_end = request.args.get('period2_end')

        if not all([period1_start, period1_end, period2_start, period2_end]):
            return jsonify({'error': 'All date parameters required'}), 400

        # Parse dates
        p1_start = datetime.strptime(period1_start, '%Y-%m-%d')
        p1_end = datetime.strptime(period1_end, '%Y-%m-%d')
        p2_start = datetime.strptime(period2_start, '%Y-%m-%d')
        p2_end = datetime.strptime(period2_end, '%Y-%m-%d')

        # Get period 1 data
        p1_expenses = Expense.query.filter(
            Expense.user_id == current_user.id,
            Expense.date >= p1_start,
            Expense.date <= p1_end
        ).all()

        # Get period 2 data
        p2_expenses = Expense.query.filter(
            Expense.user_id == current_user.id,
            Expense.date >= p2_start,
            Expense.date <= p2_end
        ).all()

        # Calculate totals
        p1_total = sum(e.amount for e in p1_expenses)
        p2_total = sum(e.amount for e in p2_expenses)

        # Calculate by category
        p1_by_category = {}
        p2_by_category = {}

        for expense in p1_expenses:
            p1_by_category[expense.category] = p1_by_category.get(expense.category, 0) + expense.amount

        for expense in p2_expenses:
            p2_by_category[expense.category] = p2_by_category.get(expense.category, 0) + expense.amount

        # Calculate change
        change_amount = p2_total - p1_total
        change_percentage = ((p2_total - p1_total) / p1_total * 100) if p1_total > 0 else 0

        return jsonify({
            'period1': {
                'start': period1_start,
                'end': period1_end,
                'total': float(p1_total),
                'count': len(p1_expenses),
                'by_category': {cat: float(amt) for cat, amt in p1_by_category.items()}
            },
            'period2': {
                'start': period2_start,
                'end': period2_end,
                'total': float(p2_total),
                'count': len(p2_expenses),
                'by_category': {cat: float(amt) for cat, amt in p2_by_category.items()}
            },
            'change': {
                'amount': float(change_amount),
                'percentage': round(change_percentage, 1)
            }
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/analytics/trends', methods=['GET'])
@login_required
def get_spending_trends():
    """Get spending trends with simple predictions"""
    try:
        months = request.args.get('months', 6, type=int)

        # Get data for the last N months
        end_date = datetime.now()
        start_date = end_date - relativedelta(months=months)

        # Query expenses grouped by month
        expenses = db.session.query(
            extract('year', Expense.date).label('year'),
            extract('month', Expense.date).label('month'),
            func.sum(Expense.amount).label('total')
        ).filter(
            and_(
                Expense.user_id == current_user.id,
                Expense.date >= start_date,
                Expense.date <= end_date
            )
        ).group_by('year', 'month').order_by('year', 'month').all()

        # Format historical data
        historical = []
        for year, month, total in expenses:
            historical.append({
                'year': int(year),
                'month': int(month),
                'total': float(total),
                'date': f"{int(year)}-{int(month):02d}"
            })

        # Simple trend calculation (average of last 3 months)
        if len(historical) >= 3:
            recent_avg = sum(h['total'] for h in historical[-3:]) / 3
            # Predict next 3 months based on recent average
            predictions = []
            current_date = end_date
            for i in range(1, 4):
                pred_date = current_date + relativedelta(months=i)
                predictions.append({
                    'year': pred_date.year,
                    'month': pred_date.month,
                    'predicted': float(recent_avg),
                    'date': f"{pred_date.year}-{pred_date.month:02d}"
                })
        else:
            predictions = []

        return jsonify({
            'historical': historical,
            'predictions': predictions,
            'trend': 'stable' if len(historical) < 2 else ('increasing' if historical[-1]['total'] > historical[0]['total'] else 'decreasing')
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/analytics/top-expenses', methods=['GET'])
@login_required
def get_top_expenses():
    """Get top expenses and most frequent categories"""
    try:
        limit = request.args.get('limit', 10, type=int)
        days = request.args.get('days', 30, type=int)
        category = request.args.get('category')

        # Calculate date range
        end_date = datetime.now()
        start_date = end_date - timedelta(days=days)

        # Build query
        query = Expense.query.filter(
            Expense.user_id == current_user.id,
            Expense.date >= start_date,
            Expense.date <= end_date
        )

        if category:
            query = query.filter(Expense.category == category)

        # Get top expenses by amount
        top_expenses = query.order_by(Expense.amount.desc()).limit(limit).all()

        # Get category frequency and totals
        category_stats = db.session.query(
            Expense.category,
            func.count(Expense.id).label('count'),
            func.sum(Expense.amount).label('total')
        ).filter(
            and_(
                Expense.user_id == current_user.id,
                Expense.date >= start_date,
                Expense.date <= end_date
            )
        ).group_by(Expense.category).order_by(func.sum(Expense.amount).desc()).all()

        return jsonify({
            'top_expenses': [e.to_dict() for e in top_expenses],
            'category_stats': [
                {
                    'category': cat,
                    'count': count,
                    'total': float(total)
                }
                for cat, count, total in category_stats
            ],
            'date_range': {
                'start': start_date.strftime('%Y-%m-%d'),
                'end': end_date.strftime('%Y-%m-%d'),
                'days': days
            }
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/analytics/heatmap', methods=['GET'])
@login_required
def get_spending_heatmap():
    """Get daily spending data for calendar heatmap"""
    try:
        year = request.args.get('year', datetime.now().year, type=int)
        month = request.args.get('month', type=int)  # Optional

        # Build query
        query = Expense.query.filter(
            Expense.user_id == current_user.id,
            extract('year', Expense.date) == year
        )

        if month:
            query = query.filter(extract('month', Expense.date) == month)

        # Get expenses
        expenses = query.all()

        # Group by date
        heatmap_data = {}
        for expense in expenses:
            date_key = expense.date.strftime('%Y-%m-%d')
            heatmap_data[date_key] = heatmap_data.get(date_key, 0) + expense.amount

        # Convert to list format
        heatmap_list = [
            {'date': date, 'amount': float(amount)}
            for date, amount in heatmap_data.items()
        ]

        return jsonify({
            'year': year,
            'month': month,
            'data': heatmap_list,
            'max_amount': float(max(heatmap_data.values())) if heatmap_data else 0,
            'total_days': len(heatmap_data)
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/analytics/budget-performance', methods=['GET'])
@login_required
def get_budget_performance():
    """Get historical budget adherence data"""
    try:
        months = request.args.get('months', 6, type=int)

        # Calculate date range
        end_date = datetime.now()
        start_date = end_date - relativedelta(months=months)

        # Get all budgets in the date range
        budgets = Budget.query.filter(
            Budget.user_id == current_user.id,
            and_(
                Budget.year >= start_date.year,
                Budget.year <= end_date.year
            )
        ).all()

        # Organize by month/year
        performance_data = {}

        for budget in budgets:
            key = f"{budget.year}-{budget.month:02d}"

            # Skip if outside our range
            budget_date = datetime(budget.year, budget.month, 1)
            if budget_date < start_date or budget_date > end_date:
                continue

            if key not in performance_data:
                performance_data[key] = {
                    'year': budget.year,
                    'month': budget.month,
                    'budgets': [],
                    'total_budget': 0,
                    'total_spent': 0
                }

            # Get actual spending for this category/month
            spent = db.session.query(func.sum(Expense.amount)).filter(
                and_(
                    Expense.user_id == current_user.id,
                    Expense.category == budget.category,
                    extract('year', Expense.date) == budget.year,
                    extract('month', Expense.date) == budget.month
                )
            ).scalar() or 0

            performance_data[key]['budgets'].append({
                'category': budget.category,
                'budget': budget.amount,
                'spent': float(spent),
                'percentage': round((spent / budget.amount * 100) if budget.amount > 0 else 0, 1)
            })

            performance_data[key]['total_budget'] += budget.amount
            performance_data[key]['total_spent'] += spent

        # Calculate overall percentages
        for key in performance_data:
            data = performance_data[key]
            data['overall_percentage'] = round(
                (data['total_spent'] / data['total_budget'] * 100) if data['total_budget'] > 0 else 0,
                1
            )
            data['total_budget'] = float(data['total_budget'])
            data['total_spent'] = float(data['total_spent'])

        # Sort by date
        sorted_performance = sorted(
            performance_data.values(),
            key=lambda x: (x['year'], x['month'])
        )

        return jsonify({
            'months': months,
            'performance': sorted_performance
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/reports/generate-pdf', methods=['GET'])
@login_required
def generate_pdf_report():
    """Generate and download PDF expense report"""
    try:
        # Get parameters
        start_date = request.args.get('start_date')
        end_date = request.args.get('end_date')
        include_charts = request.args.get('include_charts', 'true').lower() == 'true'

        # Use default date range if not provided (last 30 days)
        if not start_date or not end_date:
            end = datetime.now()
            start = end - timedelta(days=30)
            start_date = start.strftime('%Y-%m-%d')
            end_date = end.strftime('%Y-%m-%d')

        # Parse dates
        start = datetime.strptime(start_date, '%Y-%m-%d')
        end = datetime.strptime(end_date, '%Y-%m-%d')

        # Get expenses for the date range
        expenses = Expense.query.filter(
            Expense.user_id == current_user.id,
            Expense.date >= start,
            Expense.date <= end
        ).order_by(Expense.date.desc()).all()

        # Get budgets for the period
        budgets = Budget.query.filter(
            Budget.user_id == current_user.id
        ).all()

        # Generate PDF
        pdf_data = reports.generate_expense_report(
            user=current_user,
            expenses=expenses,
            budgets=budgets,
            date_range={'start': start_date, 'end': end_date},
            include_charts=include_charts
        )

        # Create response
        response = Response(pdf_data, mimetype='application/pdf')
        response.headers['Content-Disposition'] = f'attachment; filename=expense_report_{start_date}_to_{end_date}.pdf'

        return response

    except Exception as e:
        return jsonify({'error': str(e)}), 400


# Language/i18n API Endpoints

@app.route('/api/language', methods=['GET'])
def get_current_language():
    """Get the current language setting"""
    current_lang = get_locale()
    return jsonify({
        'language': current_lang,
        'supported_languages': app.config['BABEL_SUPPORTED_LOCALES']
    })


@app.route('/api/language', methods=['POST'])
def set_language():
    """Set language preference (session or user profile)"""
    data = request.get_json()
    language = data.get('language', 'en')

    # Validate language
    if language not in app.config['BABEL_SUPPORTED_LOCALES']:
        return jsonify({'error': 'Unsupported language'}), 400

    # Store in session
    session['language'] = language

    # If user is logged in, update their profile
    if current_user.is_authenticated and hasattr(current_user, 'language'):
        try:
            current_user.language = language
            current_user.updated_at = datetime.utcnow()
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            # Continue anyway - session language is set

    return jsonify({
        'message': 'Language updated successfully',
        'language': language
    })


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
