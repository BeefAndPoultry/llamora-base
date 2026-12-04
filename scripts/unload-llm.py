#!/usr/bin/env python3
"""Unload the currently loaded LLM model from the llama.cpp server.

This frees up VRAM so you can run other GPU-intensive applications (like games)
without the LLM model consuming memory. It queries the llama.cpp server's
/models/unload endpoint to remove the loaded model.

Usage:
    unload-llm.py [--host HOST] [--port PORT]

The script will:
1. Read the API key from /etc/llama-cpp/apikey
2. Read the host/port from /etc/sysconfig/llama-server (or use defaults)
3. Query the server to find the currently loaded model
4. Send a POST request to /models/unload to unload it
5. Report success or failure
"""

import argparse
import json
import sys
import urllib.request
import urllib.error
from pathlib import Path

API_KEY_PATH = "/etc/llama-cpp/apikey"
SERVICES_CONFIG_PATH = "/etc/sysconfig/llama-server"
HOST_DEFAULT = "127.0.0.1"
PORT_DEFAULT = 9931


def read_env_file(path):
    """Read a KEY=value file (like /etc/sysconfig/<svc>) into a dict."""
    values = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"')
    except OSError:
        return None
    return values


def get_api_key():
    """Read the API key from the standard location."""
    try:
        with open(API_KEY_PATH, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def get_server_info():
    """Get host, port, and model from config files."""
    sysconfig = read_env_file(SERVICES_CONFIG_PATH)
    host = sysconfig.get("LLAMA_HOST") if sysconfig else None
    port = sysconfig.get("LLAMA_PORT") if sysconfig else None
    
    host = host or HOST_DEFAULT
    port = int(port) if port and port.isdigit() else PORT_DEFAULT
    
    # Try to read the model ID from models.ini
    model_id = None
    models_ini = Path("/var/lib/llama-cpp/models.ini")
    if models_ini.exists():
        try:
            import configparser
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            parser.optionxform = str
            parser.read(models_ini, encoding="utf-8")
            
            # Get the first non-* section (the active model)
            for section in parser.sections():
                if section != "*":
                    model_id = section
                    break
        except Exception:
            pass
    
    return host, port, model_id


def unload_model(host, port, api_key, model_id=None):
    """Unload the model from the llama.cpp server.
    
    If model_id is provided, unloads that specific model.
    Otherwise, tries to unload the currently loaded model.
    """
    base_url = f"http://{host}:{port}"
    
    # If we don't have a model ID, try to get it from the server
    if not model_id:
        try:
            req = urllib.request.Request(
                f"{base_url}/v1/models",
                headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode())
                models = data.get("data", [])
                if models:
                    model_id = models[0].get("id")
        except Exception:
            pass
    
    if not model_id:
        print("No model ID found. The server may not have a model loaded.")
        print("You can try specifying the model manually with --model")
        return False
    
    # Unload the model
    unload_url = f"{base_url}/models/unload"
    payload = json.dumps({"model": model_id}).encode("utf-8")
    
    req = urllib.request.Request(
        unload_url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}" if api_key else {},
        },
        method="POST",
    )
    
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
            if result.get("success"):
                print(f"✓ Successfully unloaded model: {model_id}")
                print("VRAM has been freed.")
                return True
            else:
                print(f"✗ Server returned unsuccessful response: {result}")
                return False
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"✗ Model not found or already unloaded: {model_id}")
        else:
            print(f"✗ HTTP error {e.code}: {e.reason}")
        return False
    except Exception as e:
        print(f"✗ Failed to unload model: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Unload the LLM model from the llama.cpp server to free VRAM"
    )
    parser.add_argument(
        "--host",
        help=f"Server host (default: {HOST_DEFAULT} or from sysconfig)",
    )
    parser.add_argument(
        "--port",
        type=int,
        help=f"Server port (default: {PORT_DEFAULT} or from sysconfig)",
    )
    parser.add_argument(
        "--model",
        help="Model ID to unload (default: auto-detect from server)",
    )
    
    args = parser.parse_args()
    
    # Get server info from config
    config_host, config_port, config_model = get_server_info()
    
    # Override with command-line args if provided
    host = args.host or config_host
    port = args.port or config_port
    model_id = args.model or config_model
    
    api_key = get_api_key()
    
    print(f"Connecting to llama.cpp server at {host}:{port}")
    if model_id:
        print(f"Target model: {model_id}")
    
    success = unload_model(host, port, api_key, model_id)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()