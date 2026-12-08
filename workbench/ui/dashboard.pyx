"""Launch with streamlit run app.py."""

import streamlit as st

from workbench.ui.portfolio import portfolio_workbench
from workbench.ui.research import research_tools
from workbench.ui.single import single_workbench

def main():
    st.set_page_config(page_title="Quant Workbench", page_icon="📊", layout="wide")
    st.title("Quant Workbench")
    mode = st.sidebar.radio("Backtest mode", ["Single instrument", "Portfolio", "Research tools"])
    if mode == "Research tools":
        research_tools()
    elif mode == "Portfolio":
        portfolio_workbench()
    else:
        single_workbench()
