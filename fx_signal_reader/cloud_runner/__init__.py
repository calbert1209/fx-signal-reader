"""Serverless GCP Cloud Runner package for live FX signal scheduling."""

from fx_signal_reader.cloud_runner.app import create_app

__all__ = ["create_app"]
