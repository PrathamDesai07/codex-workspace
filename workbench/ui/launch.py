"""Small launchers for Streamlit's script-based rerun protocol."""

from importlib.resources import files
import sys


def main():
    from streamlit.web import cli
    script = files("workbench.ui").joinpath("_streamlit_app.py")
    sys.argv[1:1] = ["run", str(script)]
    return cli.main()
