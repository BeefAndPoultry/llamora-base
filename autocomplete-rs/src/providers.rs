//! Provider API calls (port of `_build_payload` + `openai_completion`).

use crate::config::Config;
use crate::prompt;
use serde_json::{json, Value};

pub struct CompletionResult {
    /// Newline-separated suggested commands.
    pub content: String,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// `created` field from the API response, if any.
    pub created: Option<u64>,
}

fn anthropic_tool() -> Value {
    json!({
        "name": "bash_completions",
        "description": "syntactically correct command-line suggestions",
        "input_schema": commands_schema()
    })
}

fn commands_schema() -> Value {
    json!({
        "type": "object",
        "properties": {
            "commands": {
                "type": "array",
                "items": {"type": "string", "description": "A suggested command"}
            }
        },
        "required": ["commands"]
    })
}

/// Build the request payload for the active provider (port of `_build_payload`).
fn build_payload(cfg: &Config, user_input: &str) -> Value {
    let system_prompt = prompt::system_message_prompt();
    let user_prompt = prompt::build_prompt(user_input, cfg);
    let base = json!({
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": cfg.temperature,
    });

    match cfg.provider.to_lowercase().as_str() {
        "anthropic" => {
            let mut p = base;
            let messages = p["messages"].take();
            p["system"] = messages[0]["content"].clone();
            p["messages"] = json!([{"role": "user", "content": messages[1]["content"]}]);
            p["max_tokens"] = json!(1024);
            p["tool_choice"] = json!({"type": "tool", "name": "bash_completions"});
            // Anthropic's tool schema uses input_schema (not `parameters`).
            p["tools"] = json!([anthropic_tool()]);
            p
        }
        "groq" => {
            let mut p = base;
            p["response_format"] = json!({"type": "json_object"});
            if let Some(effort) = reasoning_effort_field(cfg) {
                p["reasoning_effort"] = effort;
            }
            p
        }
        "ollama" => {
            let mut p = base;
            p["format"] = json!("json");
            p["stream"] = json!(false);
            p["options"] = json!({"temperature": cfg.temperature});
            p
        }
        // OpenAI (and OpenAI-compatible servers): force the tool call, or —
        // in json_mode — request a JSON object via response_format instead.
        _ => {
            let mut p = base;
            // Cap completions: with reasoning disabled some models (e.g. local
            // llama.cpp servers) can ramble past the tool call otherwise.
            p["max_tokens"] = json!(1024);
            if cfg.json_mode {
                // Forced tool calls can conflict with the prompt's "return a
                // JSON object" instruction on some servers (llama.cpp with
                // reasoning disabled degenerates into a repetition loop);
                // response_format asks for the same JSON without the fight.
                p["response_format"] = json!({"type": "json_object"});
            } else {
                let func = json!({
                    "name": "bash_completions",
                    "description": "syntactically correct command-line suggestions",
                    "parameters": commands_schema(),
                });
                p["tool_choice"] = json!({"type": "function", "function": func});
                p["tools"] = json!([{"type": "function", "function": func}]);
            }
            if let Some(effort) = reasoning_effort_field(cfg) {
                p["reasoning_effort"] = effort;
            }
            p
        }
    }
}

/// The configured `reasoning_effort` value, if set (openai/groq only;
/// anthropic and ollama payloads don't accept it).
fn reasoning_effort_field(cfg: &Config) -> Option<Value> {
    let effort = cfg.reasoning_effort.trim();
    if effort.is_empty() {
        None
    } else {
        Some(json!(effort))
    }
}

/// Pull a string list out of a parsed JSON object, accepting either the tool
/// schema's `commands` key or the prompt's `completions` key (models follow
/// the prompt's wording when answering in content instead of a tool call).
fn command_list(v: &Value) -> Result<Vec<String>, String> {
    for key in ["commands", "completions"] {
        if let Some(a) = v[key].as_array() {
            return Ok(a.iter().filter_map(|x| x.as_str().map(String::from)).collect());
        }
    }
    Err("malformed response: no commands/completions field".into())
}

/// Strip surrounding markdown code fences, if any.
fn strip_code_fences(s: &str) -> &str {
    let t = s.trim();
    let t = t
        .strip_prefix("```json")
        .or_else(|| t.strip_prefix("```"))
        .unwrap_or(t);
    t.strip_suffix("```").unwrap_or(t).trim()
}

/// Extract the command list from a provider's response body.
fn extract_commands(provider: &str, body: &Value) -> Result<Vec<String>, String> {
    let commands: Vec<String> = match provider.to_lowercase().as_str() {
        "anthropic" => {
            let v = body
                .pointer("/content/0/input/commands")
                .ok_or("malformed response: no content[0].input.commands")?;
            v.as_array()
                .map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect())
                .ok_or("malformed response: commands is not a list")?
        }
        "groq" | "ollama" => {
            let raw = if provider.eq_ignore_ascii_case("ollama") {
                body.pointer("/message/content")
            } else {
                body.pointer("/choices/0/message/content")
            }
            .and_then(|v| v.as_str())
            .ok_or("malformed response: no message content")?;
            let parsed: Value = serde_json::from_str(raw)
                .map_err(|_| format!("malformed response: content is not JSON: {raw}"))?;
            command_list(&parsed)?
        }
        _ => {
            let msg = body
                .pointer("/choices/0/message")
                .ok_or("malformed response: no choices[0].message")?;
            if let Some(raw) = msg.pointer("/tool_calls/0/function/arguments").and_then(Value::as_str)
            {
                // Preferred path: the forced tool call's arguments.
                let parsed: Value = serde_json::from_str(raw)
                    .map_err(|_| format!("malformed response: arguments not JSON: {raw}"))?;
                command_list(&parsed)?
            } else {
                // Fallback: some models answer the prompt's "return a JSON
                // object" instruction with JSON content instead of a tool
                // call (observed on llama.cpp with reasoning disabled).
                let raw = msg
                    .get("content")
                    .and_then(Value::as_str)
                    .ok_or("malformed response: no tool_calls[0].function.arguments")?;
                let parsed: Value = serde_json::from_str(strip_code_fences(raw))
                    .map_err(|_| format!("malformed response: content is not JSON: {raw}"))?;
                command_list(&parsed)?
            }
        }
    };
    Ok(commands
        .into_iter()
        .filter(|s| !s.trim().is_empty())
        .collect())
}

fn usage_tokens(provider: &str, body: &Value) -> (u64, u64) {
    if provider.eq_ignore_ascii_case("anthropic") {
        (
            body.pointer("/usage/input_tokens").and_then(Value::as_u64).unwrap_or(0),
            body.pointer("/usage/output_tokens").and_then(Value::as_u64).unwrap_or(0),
        )
    } else {
        (
            body.pointer("/usage/prompt_tokens").and_then(Value::as_u64).unwrap_or(0),
            body.pointer("/usage/completion_tokens").and_then(Value::as_u64).unwrap_or(0),
        )
    }
}

fn status_message(code: u16, body: &str) -> String {
    match code {
        400 => "Bad Request: The API request was invalid or malformed.".into(),
        401 => "Unauthorized: The provided API key is invalid or missing.".into(),
        429 => "Too Many Requests: The API rate limit has been exceeded.".into(),
        500 => "Internal Server Error: An unexpected error occurred on the API server.".into(),
        other => format!("Unknown Error: Unexpected status code {other} received. Response: {body}"),
    }
}

/// Call the configured provider (port of `openai_completion`, including the
/// 2-attempt retry and per-status error messages).
pub fn complete(cfg: &Config, user_input: &str) -> Result<CompletionResult, String> {
    let provider = cfg.provider.to_lowercase();
    let api_key = cfg.active_api_key().to_string();
    if api_key.is_empty() && provider != "ollama" {
        let env_var = match provider.as_str() {
            "anthropic" => "ANTHROPIC_API_KEY",
            "groq" => "GROQ_API_KEY",
            _ => "OPENAI_API_KEY",
        };
        return Err(format!(
            "ACSH_ACTIVE_API_KEY not set. Please set it with: export {env_var}=<your-api-key>"
        ));
    }

    let endpoint = cfg.endpoint();
    let payload = build_payload(cfg, user_input);
    let body = serde_json::to_string(&payload)
        .map_err(|e| format!("failed to serialize request: {e}"))?;
    let debug = std::env::var("ACSH_DEBUG").is_ok();
    if debug {
        eprintln!("[acsh-debug] POST {endpoint}\n[acsh-debug] payload: {body}");
    }

    let agent = ureq::AgentBuilder::new()
        .timeout(std::time::Duration::from_secs(cfg.timeout))
        .build();

    let mut last_err = String::from("no attempt made");
    for attempt in 1..=2u32 {
        let mut req = agent.post(&endpoint).set("Content-Type", "application/json");
        match provider.as_str() {
            "anthropic" => {
                req = req.set("anthropic-version", "2023-06-01").set("x-api-key", &api_key);
            }
            "ollama" => {}
            _ => {
                req = req.set("Authorization", &format!("Bearer {api_key}"));
            }
        }
        match req.send_string(&body) {
            Ok(resp) => {
                let code = resp.status();
                let text = resp.into_string().unwrap_or_default();
                if debug {
                    eprintln!("[acsh-debug] response ({code}): {text}");
                }
                if code == 200 {
                    let parsed: Value = serde_json::from_str(&text)
                        .map_err(|_| format!("malformed JSON response: {text}"))?;
                    let commands = extract_commands(&provider, &parsed)?;
                    let (prompt_tokens, completion_tokens) = usage_tokens(&provider, &parsed);
                    let created = parsed.get("created").and_then(Value::as_u64);
                    return Ok(CompletionResult {
                        content: commands.join("\n"),
                        prompt_tokens,
                        completion_tokens,
                        created,
                    });
                }
                last_err = status_message(code, &text);
                eprintln!("API call failed with status {code}. Retrying... (Attempt {attempt} of 2)");
                if attempt < 2 {
                    std::thread::sleep(std::time::Duration::from_secs(1));
                }
            }
            Err(e) => {
                last_err = format!("request failed: {e}");
                eprintln!("API call failed: {e}. Retrying... (Attempt {attempt} of 2)");
                if attempt < 2 {
                    std::thread::sleep(std::time::Duration::from_secs(1));
                }
            }
        }
    }
    Err(last_err)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(provider: &str, reasoning: &str) -> Config {
        let mut c = Config::default();
        c.provider = provider.into();
        c.reasoning_effort = reasoning.into();
        c
    }

    #[test]
    fn openai_payload_caps_tokens_and_forces_tool() {
        let p = build_payload(&cfg("openai", ""), "git commit");
        assert_eq!(p["max_tokens"], 1024);
        assert_eq!(p["tool_choice"]["type"], "function");
        assert!(p["tools"][0]["function"]["name"] == "bash_completions");
        assert!(p.get("reasoning_effort").is_none(), "empty effort must not be sent");
    }

    #[test]
    fn json_mode_uses_response_format_instead_of_tools() {
        let mut c = cfg("openai", "none");
        c.json_mode = true;
        let p = build_payload(&c, "git commit");
        assert!(p.get("tools").is_none(), "json_mode must not send tools");
        assert!(p.get("tool_choice").is_none(), "json_mode must not force a tool call");
        assert_eq!(p["response_format"]["type"], "json_object");
        assert_eq!(p["reasoning_effort"], "none", "reasoning control still applies");
    }

    #[test]
    fn openai_parser_falls_back_to_content_json() {
        // Tool call arguments win when present.
        let with_tool = json!({"choices":[{"message":{"content":"ignored",
            "tool_calls":[{"function":{"arguments":"{\"commands\": [\"a\"]}"}}]}}]});
        assert_eq!(extract_commands("openai", &with_tool).unwrap(), vec!["a".to_string()]);
        // Fallback: `commands` key.
        let cmds = json!({"choices":[{"message":{"content":"{\"commands\": [\"x\", \"y\"]}"}}]});
        assert_eq!(extract_commands("openai", &cmds).unwrap(), vec!["x".to_string(), "y".to_string()]);
        // Fallback: `completions` key (the prompt's wording).
        let compl = json!({"choices":[{"message":{"content":"{\"completions\": [\"z\"]}"}}]});
        assert_eq!(extract_commands("openai", &compl).unwrap(), vec!["z".to_string()]);
        // Fallback: fenced JSON.
        let fenced = json!({"choices":[{"message":{"content":"```json\n{\"completions\": [\"f\"]}\n```"}}]});
        assert_eq!(extract_commands("openai", &fenced).unwrap(), vec!["f".to_string()]);
        // Neither a tool call nor parseable JSON -> error.
        let junk = json!({"choices":[{"message":{"content":"I cannot help with that."}}]});
        assert!(extract_commands("openai", &junk).is_err());
    }

    #[test]
    fn reasoning_effort_forwarded_when_set() {
        let p = build_payload(&cfg("openai", "none"), "git commit");
        assert_eq!(p["reasoning_effort"], "none");
        let g = build_payload(&cfg("groq", "low"), "git commit");
        assert_eq!(g["reasoning_effort"], "low");
    }

    #[test]
    fn anthropic_and_ollama_never_get_reasoning_effort() {
        for prov in ["anthropic", "ollama"] {
            let p = build_payload(&cfg(prov, "none"), "git commit");
            assert!(p.get("reasoning_effort").is_none(), "{prov} must not send reasoning_effort");
        }
    }
}