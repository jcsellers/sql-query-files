FROM apify/actor-python:3.12

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && python -c "import sql_query_files.main"

CMD ["python", "-m", "sql_query_files"]
