# Candidate Profile: Alex Morgan (REPLACE WITH YOUR OWN DETAILS)

> **Setup Note:** Everything below is fictional placeholder data so the pipeline and unit tests work out of the box. Replace every section with your own truthful information before running `/scout`, `/tailor`, or `/apply`, and keep `candidate_config.json`, `scripts/screening_answers.json`, and `cv/*.tex` in sync.

## Personal Details
- **Full Name**: Alex Morgan
- **First Name**: Alex
- **Last Name**: Morgan
- **Email**: alex.morgan@example.com
- **Phone**: +49 170 0000000
- **Address**: Musterstraße 10, 10115 Berlin, Germany
- **Date of Birth**: 01 January 2001
- **Nationality / Residence**: Resident in Berlin, Germany
- **Profile Photo**: Optional (`data/profile_photo.jpg` for platform avatars only — do NOT embed in ATS CVs unless you intentionally want a photo).
- **Work Authorization**: Enrolled University Student in Germany (Eligible for Werkstudent positions up to 20h/week during semester, and full-time during semester breaks; voluntary internships / freiwilliges Praktikum). Valid work authorization.
- **Mandatory Internship Policy**: Do NOT apply for mandatory internships ("Pflichtpraktikum") unless you actually hold a mandatory internship requirement. Adjust `filters.reject_mandatory_internship` in `candidate_config.json` to match your situation.
- **Documents Available**: ONLY tailored CV (`Alex_Morgan_CV.pdf` / `Lebenslauf_Alex_Morgan.pdf`) and Cover Letter (`Alex_Morgan_Cover_Letter.pdf` / `Anschreiben_Alex_Morgan.pdf`). If you do not upload transcripts or enrollment certificates automatically, instruct the agent to abort and mark `SKIPPED_MISSING_DOCS` when a portal mandates them.
- **Graduation & Studies Duration**: Enrolled in M.Sc. Economics at Sample University Berlin (Expected Graduation: September 2027; 3–4 semesters remaining). NEVER invent graduation dates.
- **Earliest Start Date**: Immediately / 01.01.2027
- **Expected Salary / Hourly Rate**: 16–18 EUR/h (or standard Working Student compensation)
- **Standard Portal Password**: `$PORTAL_PASSWORD` (see `.env` in workspace root — never hardcode passwords in tracked files)
- **LinkedIn**: https://linkedin.com/in/alex-morgan-example

## Education
1. **Master of Science (M.Sc.), Economics**
   - **Institution**: Sample University Berlin, Germany
   - **Dates**: Oct. 2025 – Sep. 2027 (expected)
   - **Focus**: Applied Econometrics, Financial Economics, Quantitative Data Analysis
2. **Bachelor of Science (B.Sc.), Business Administration — GPA 1.5**
   - **Institution**: Example Technical University, Germany
   - **Dates**: Oct. 2021 – Jul. 2025
   - **Focus**: Corporate Finance, Accounting, Statistics

## Work Experience (2+ Years Combined Practical Experience)
1. **Working Student — Operations & Data Analytics**
   - **Company**: Northstar Analytics GmbH, Berlin, Germany
   - **Dates**: May 2025 – present
   - **Interview-Verified Scope**:
     - **KPI & Variance Reporting**: Build and maintain weekly operational cost and delivery-variance dashboards in MS Excel (Pivot Tables, XLOOKUP) and SQL.
     - **Data Cleaning & Automation**: Write Python (`Pandas`) scripts to reconcile supplier CSV exports against internal order logs, cutting manual reporting effort.
     - **Cross-Team Coordination**: Coordinate with operations leads to investigate recurring cost anomalies and document process improvements.
2. **Junior Financial Analyst**
   - **Company**: Acme Retail Group, Berlin, Germany
   - **Dates**: Apr. 2023 – Sep. 2024
   - **Interview-Verified Scope**:
     - **AP/AR & Statement Reconciliation**: Reconciled vendor invoices, monthly ledger balances, and payment-provider statements using structured MS Excel models.
     - **Monthly Closing Support**: Prepared plan-vs-actual cost tables and variance commentary for monthly management reviews.

## Quantitative & Academic Projects
1. **European Inflation Pass-Through Panel Study (Python & SQL)** *(2026 — Sample University Berlin)*
   - Built a clean SQL and Python (`Pandas`, `statsmodels`) workflow merging public Eurostat HICP and retail price-index series to measure cost pass-through and margin sensitivity.
   - Automated monthly plan-vs-actual variance summaries exported to MS Excel.

## Skills & Competencies
- **Finance, Accounting & Analytics**: Financial & Cost Analysis, Account Reconciliation, Variance Analysis, Monthly Closing Support, KPI Reporting.
- **Data & Tools**: MS Excel (Advanced: Pivot Tables, XLOOKUP/VLOOKUP, Financial Models), Python (`Pandas`, `NumPy`, `statsmodels`), SQL, MS PowerPoint, LaTeX.
- **Languages**:
  - **English: C1 (Fluent / Verhandlungssicher)**
  - **German: B1 (Intermediate / Mittelstufe)** *(Update this & `candidate_config.json` to match your actual level!)*
- **Target Role Types**: Werkstudent (Working Student), Freiwilliges Praktikum (Voluntary Internship), Part-Time (Teilzeit <=20h/wk).
- **Target Fields**: Finance, Accounting, Controlling, Operations, Financial Analysis, Business/Data Analytics, Economics Research.
- **Target Locations**: Berlin, Potsdam (and immediate surroundings) — Office or Hybrid ONLY.
