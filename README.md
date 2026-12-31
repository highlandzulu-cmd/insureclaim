# InsureClaim — AI and RAG Based Insurance Claim Management System

DBMS Laboratory (CD252IA) mini-project. PostgreSQL 16 + pgvector, Python/Flask, Tesseract OCR, a local LLM.
All names, policies, garages and documents are fictional sample data.

## Run it on your laptop (Mac or Windows)
**1. Install Docker Desktop** from https://www.docker.com/products/docker-desktop/ and open it once to finish its setup.
Have about 6 GB of free space.

**2. Download this project:** green **Code** button on GitHub > **Download ZIP**, then unzip it.

**3. Double-click the start file** in the unzipped folder:
- Mac: `START-Mac.command`
- Windows: `START-Windows.bat`

The first start downloads everything and takes several minutes. After that it takes seconds.
Your browser then opens http://127.0.0.1:5050.

**4. Optional, for written AI answers:** install Ollama from https://ollama.com/download, then double-click the start file
again. It downloads the AI model (2 GB). Without it everything else works, and the Ask page shows the matching policy clauses.

| Role | Email | Password |
|---|---|---|
| Customer | rahul@gmail.com (also priya@gmail.com) | Demo@123 |
| Claims officer | officer@insureclaim.in | Demo@123 |
| Administrator | admin@insureclaim.in | Demo@123 |

To use two logins at once, open the customer at http://127.0.0.1:5050 and the officer at http://localhost:5050.

### If something goes wrong
- **Mac says the file can't be opened:** System Settings > Privacy & Security > Open Anyway.
- **Windows shows a blue warning:** More info > Run anyway.
- **"Docker is not ready":** open Docker Desktop, wait until it says it is running, then try again.
- **Port 5050 is already in use:** close the other program using it, or another copy of this project.

Run these in a terminal inside this folder:
```bash
docker compose stop                          # stop it
docker compose down                          # stop and erase practice claims; the next start has fresh demo data
```

## Run it without Docker (the original Mac setup)
```bash
./run.sh
```
The first run creates the Python environment, a private database in `.pgdata`
(port 5433, localhost only) and loads the demo data.

```bash
.venv/bin/python manage.py reset                    # fresh demo data (do this before a presentation)
.venv/bin/python manage.py stop                     # stop the database
.venv/bin/python -m unittest discover -s tests -v   # 26 tests on a throw-away database
.venv/bin/python tests/eval_assistant.py            # assistant accuracy on 14 coverage questions
```

### What this needs
1. PostgreSQL 16, Tesseract OCR, Python 3.12 or 3.13, Ollama.
2. pgvector **built for PostgreSQL 16** (Homebrew's package targets newer versions):
   `PG_CONFIG=/path/to/postgresql@16/bin/pg_config make && make install` inside the pgvector source.
3. `ollama pull llama3.2:3b` (about 2 GB). Without it the assistant still shows the retrieved clauses.
4. `./run.sh`. The first run downloads the embedding model (about 90 MB).

## Layout
```
db/01_schema.sql              tables, keys, CHECK / UNIQUE / EXCLUDE constraints, indexes
db/02_logic.sql               triggers, functions, views, hash-chained audit log
db/03_security.sql            GRANT / REVOKE and Row Level Security
db/04_normalization_demo.sql  0NF -> BCNF as real tables
app/                          web application (rag.py = retrieval, pipeline.py = OCR and scoring, lab.py = DBMS Lab)
data/knowledge/               policy wording, claim guideline, FAQ (indexed into pgvector)
sample_docs.py                draws the sample police report and repair estimate (clearly marked, fictional)
data/assets/                  real damage photo, CC BY 2.0 (see CREDITS.md)
data/sample_evidence/         files to upload during the demonstration
docs/VIVA.md                  demo script, viva questions, changes the report needs
```
