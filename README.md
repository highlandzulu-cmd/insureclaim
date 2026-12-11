# InsureClaim — AI and RAG Based Insurance Claim Management System

DBMS Laboratory (CD252IA) mini-project. PostgreSQL 16 + pgvector, Python/Flask, Tesseract OCR, a local LLM.
All names, policies, garages and documents are fictional sample data.

## Run
```bash
./run.sh
```
Open http://127.0.0.1:5050. The first run creates the Python environment, a private database in `.pgdata`
(port 5433, localhost only) and loads the demo data.

| Role | Email | Password |
|---|---|---|
| Customer | rahul@gmail.com (also priya@gmail.com) | Demo@123 |
| Claims officer | officer@insureclaim.in | Demo@123 |
| Administrator | admin@insureclaim.in | Demo@123 |

```bash
.venv/bin/python manage.py reset                    # fresh demo data (do this before a presentation)
.venv/bin/python manage.py stop                     # stop the database
.venv/bin/python -m unittest discover -s tests -v   # 25 tests on a throw-away database
.venv/bin/python tests/eval_assistant.py            # assistant accuracy on 14 coverage questions
```

## Setting up another computer
1. PostgreSQL 16, Tesseract OCR, Python 3.12 or 3.13, Ollama.
2. pgvector **built for PostgreSQL 16** (Homebrew's package targets newer versions):
   `PG_CONFIG=/path/to/postgresql@16/bin/pg_config make && make install` inside the pgvector source.
3. `ollama pull llama3.2:3b` (about 2 GB). Without it the assistant still shows the retrieved clauses.
4. `./run.sh` (on Windows run its steps by hand). The first run downloads the embedding model (about 90 MB).

## Layout
```
db/01_schema.sql              tables, keys, CHECK / UNIQUE / EXCLUDE constraints, indexes
db/02_logic.sql               triggers, functions, views, hash-chained audit log
db/03_security.sql            GRANT / REVOKE and Row Level Security
db/04_normalization_demo.sql  0NF -> BCNF as real tables
app/                          web application (rag.py = retrieval, pipeline.py = OCR and scoring, lab.py = DBMS Lab)
data/knowledge/               policy wording, claim guideline, FAQ (indexed into pgvector)
data/sample_evidence/         files to upload during the demonstration
docs/VIVA.md                  demo script, viva questions, changes the report needs
```
