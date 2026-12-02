import json
import sqlite3
import time

import streamlit as st
from dotenv import load_dotenv
from src.config import INDEX, ROOT, PROCESSED
from src.ingestion import readonly
from src.answering import configured, investigate
from src.analytics import run_sql, schema

load_dotenv(ROOT / '.env')
st.set_page_config(page_title='RagQuest | Evidence desk', page_icon='🔎', layout='wide')
st.title('🔎 RagQuest')
st.caption('Media Wave Interactive · Evidence desk · UTC timestamps · INR amounts')
if not INDEX.exists():
    st.info('First run: python scripts/fetch_dataset.py, then python scripts/ingest.py')
    st.stop()

with st.sidebar:
    st.header('Investigation controls')
    if configured():
        st.success('Local Ollama model configured')
    else:
        st.info('Evidence search and SQL answers. Configure Ollama for open-ended questions.')
    kind = st.selectbox('Source', ['All', 'DOC', 'EMAIL', 'SLACK', 'SQL', 'LOG'])
    since = st.text_input('From UTC (optional)', placeholder='2026-11-01T00:00:00Z')
    until = st.text_input('Through UTC (optional)', placeholder='2026-11-25T23:59:59Z')
    st.caption('Date filters apply to dated records; documents and snapshot rows have no event timestamp. SQL calculations use their displayed WHERE clauses.')
    if st.button('New investigation'):
        st.session_state.messages = []
        st.rerun()
    if not configured():
        st.caption('Set OLLAMA_MODEL in .env to enable generated answers.')

chat, analytics, coverage = st.tabs(['Ask RagQuest', 'SQL workbench', 'Dataset coverage'])


def display_result(result):
    st.markdown(result['answer'])
    for note in result['notes']:
        st.warning(note)
    for index, calculation in enumerate(result['calculations'], 1):
        with st.expander(f'[CALC: {index}] · executed SQL'):
            st.code(calculation['sql'], language='sql')
            if calculation.get('parameters'):
                st.caption('Bound parameters')
                st.json(calculation['parameters'])
            st.dataframe([dict(zip(calculation['columns'], r)) for r in calculation['rows']], width='stretch')
            if calculation['truncated']:
                st.warning('Result limited to 200 rows. This is not the complete result set.')
            st.caption(calculation['note'])
    st.caption(f"{len(result['evidence'])} evidence excerpts · {result['mode']} mode")
    for record in result['evidence']:
        with st.expander(record['citation'] + (' · ' + record['timestamp'] if record['timestamp'] else '')):
            st.text(record['text'])
            st.caption(record['file'])
    dated = sorted((e for e in result['evidence'] if e['timestamp']), key=lambda e: e['timestamp'])
    if dated:
        with st.expander('Retrieved evidence timeline (partial)'):
            st.dataframe([{'UTC': e['timestamp'], 'Source': e['citation'], 'Excerpt': e['text'][:180]} for e in dated], width='stretch')
    st.download_button('Download answer and evidence', json.dumps(result, indent=2, ensure_ascii=False),
                       file_name='ragquest-answer.json', mime='application/json', key='download-' + str(result['created']))


with chat:
    st.info('Ask about policies, people, payments, incidents, or cross-source timelines. Try: “What are the requirements for Partner status?”')
    if 'messages' not in st.session_state:
        st.session_state.messages = []
    for message in st.session_state.messages:
        with st.chat_message('user'):
            st.write(message['question'])
        with st.chat_message('assistant'):
            display_result(message)
    question = st.chat_input('Ask a question about the MWI dataset', max_chars=3000)
    if question:
        with st.chat_message('user'):
            st.write(question)
        with st.chat_message('assistant'):
            with st.spinner('Searching evidence and checking the dataset…'):
                history = [{'question': m['question'], 'answer': m['answer']} for m in st.session_state.messages[-2:]]
                result = investigate(question, history, None if kind == 'All' else kind, since, until)
                result['created'] = time.time_ns()
            display_result(result)
        st.session_state.messages.append(result)

with analytics:
    st.subheader('Read-only SQL workbench')
    st.caption('Query company tables and log_* tables. Results are bounded to 200 rows; queries time out after 3 seconds.')
    with st.expander('Available schema'):
        st.code(schema(), language='sql')
    sql = st.text_area('SQL', 'SELECT department, COUNT(*) AS employees FROM employees GROUP BY department ORDER BY employees DESC;')
    if st.button('Run query'):
        try:
            value = run_sql(sql)
            st.dataframe([dict(zip(value['columns'], r)) for r in value['rows']], width='stretch')
            st.caption(value['note'])
            if value['truncated']:
                st.warning('Only the first 200 rows are displayed.')
        except (sqlite3.Error, ValueError) as exc:
            st.error(f'Query could not run: {exc}')

with coverage:
    with readonly(INDEX) as db:
        report = json.loads(db.execute('SELECT manifest FROM rq_build').fetchone()[0])
        counts = db.execute('SELECT kind,COUNT(*) AS records FROM rq_evidence GROUP BY kind').fetchall()
    st.metric('Indexed evidence records', f"{report['records']:,}")
    st.caption('Dataset commit: ' + report['commit'])
    st.dataframe([{'Source': r[0], 'Records': r[1]} for r in counts], width='stretch')
    st.dataframe(report['files'], width='stretch')
    for warning in report['warnings']:
        st.warning(warning)
