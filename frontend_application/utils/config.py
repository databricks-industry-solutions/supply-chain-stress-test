import os

from dotenv import load_dotenv

# Local development reads a .env file; on Databricks Apps everything comes from app.yaml.
load_dotenv()

# Serving endpoint of the LLM the in-process agent calls (app resource "llm").
LLM_ENDPOINT = os.getenv("LLM_ENDPOINT", "databricks-claude-sonnet-5-5")

# MLflow experiment that receives agent traces and user feedback (app resource "experiment").
MLFLOW_EXPERIMENT_ID = os.getenv("MLFLOW_EXPERIMENT_ID")

# Agent runs are CPU heavy (each optimization tool call solves several MIPs) and the
# default Databricks Apps compute has 2 vCPUs, so only a few run concurrently.
MAX_CONCURRENT_AGENT_RUNS = int(os.getenv("MAX_CONCURRENT_AGENT_RUNS", "4"))
