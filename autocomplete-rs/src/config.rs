//! Configuration management: `~/.autocomplete/config` (key: value lines),
//! mirroring the bash original's `ACSH_*` environment variables.

use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone)]
pub struct Config {
    pub openai_api_key: String,
    pub anthropic_api_key: String,
    pub groq_api_key: String,
    pub custom_api_key: String,
    pub provider: String,
    pub model: String,
    pub temperature: f64,
    pub endpoint: String,
    pub api_prompt_cost: f64,
    pub api_completion_cost: f64,
    pub max_history_commands: usize,
    pub max_recent_files: usize,
    /// How many lines of the command's manual page (`man <cmd>`) to include
    /// in the prompt context. Full man pages are large and slow the model
    /// down; the opening lines carry NAME/SYNOPSIS/DESCRIPTION.
    pub man_page_lines: usize,
    /// Display override for the operating-system name shown in the prompt
    /// context. Empty = detect from `/etc/os-release` (PRETTY_NAME).
    pub os_name: String,
    pub cache_dir: PathBuf,
    pub cache_size: usize,
    pub log_file: PathBuf,
    /// Per-request reasoning control for OpenAI-compatible servers
    /// (llama.cpp maps "none"/"off" to enable_thinking=false). Empty = don't send.
    pub reasoning_effort: String,
    /// Request JSON via `response_format` instead of forcing a tool call.
    /// More reliable on servers where a forced tool call conflicts with
    /// the prompt's JSON instruction (e.g. llama.cpp with reasoning off).
    pub json_mode: bool,
    /// Request timeout in seconds (env `ACSH_TIMEOUT` only, as in the original).
    pub timeout: u64,
    /// Raw file entries in order, used by `config set` to rewrite values.
    pub raw: BTreeMap<String, String>,
}

impl Default for Config {
    fn default() -> Self {
        let home = home_dir();
        Config {
            openai_api_key: String::new(),
            anthropic_api_key: String::new(),
            groq_api_key: String::new(),
            custom_api_key: String::new(),
            provider: "openai".into(),
            model: "gpt-4o".into(),
            temperature: 0.0,
            endpoint: "https://api.openai.com/v1/chat/completions".into(),
            api_prompt_cost: 0.000005,
            api_completion_cost: 0.000015,
            max_history_commands: 20,
            max_recent_files: 20,
            man_page_lines: 40,
            os_name: String::new(),
            cache_dir: home.join(".autocomplete/cache"),
            cache_size: 10,
            log_file: home.join(".autocomplete/autocomplete.log"),
            reasoning_effort: String::new(),
            json_mode: false,
            timeout: 600,
            raw: BTreeMap::new(),
        }
    }
}

pub fn home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/root"))
}

pub fn config_path() -> PathBuf {
    home_dir().join(".autocomplete/config")
}

/// Normalize a config key the way the original does: lowercase,
/// non-alphanumeric characters become underscores.
pub fn normalize_key(key: &str) -> String {
    key.trim()
        .to_lowercase()
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
        .collect()
}

impl Config {
    /// Load config from `~/.autocomplete/config`.
    ///
    /// Precedence (matches `acsh_load_config`): the file wins; API keys fall
    /// back to the well-known environment variables when unset in the file;
    /// `custom_api_key` feeds the ollama key. `ACSH_TIMEOUT` is env-only.
    pub fn load() -> Config {
        let mut cfg = Config::default();
        let path = config_path();
        if let Ok(text) = fs::read_to_string(&path) {
            for line in text.lines() {
                let Some((k, v)) = line.split_once(':') else {
                    continue;
                };
                let key = normalize_key(k);
                if key.is_empty() || key.starts_with('_') {
                    continue;
                }
                let value = v.trim().to_string();
                cfg.raw.insert(key.clone(), value.clone());
                if value.is_empty() {
                    continue;
                }
                cfg.apply_kv(&key, &value);
            }
        }

        // API-key fallbacks from the environment (original: OPENAI_API_KEY etc.)
        if cfg.openai_api_key.is_empty() {
            cfg.openai_api_key = env("OPENAI_API_KEY");
        }
        if cfg.anthropic_api_key.is_empty() {
            cfg.anthropic_api_key = env("ANTHROPIC_API_KEY");
        }
        if cfg.groq_api_key.is_empty() {
            cfg.groq_api_key = env("GROQ_API_KEY");
        }
        if cfg.custom_api_key.is_empty() {
            cfg.custom_api_key = env("LLM_API_KEY");
        }

        let t = env("ACSH_TIMEOUT");
        if !t.is_empty() {
            if let Ok(n) = t.parse() {
                cfg.timeout = n;
            }
        }
        cfg
    }

    fn apply_kv(&mut self, key: &str, value: &str) {
        match key {
            "openai_api_key" => self.openai_api_key = value.into(),
            "anthropic_api_key" => self.anthropic_api_key = value.into(),
            "groq_api_key" => self.groq_api_key = value.into(),
            "custom_api_key" => self.custom_api_key = value.into(),
            "provider" => self.provider = value.into(),
            "model" => self.model = value.into(),
            "endpoint" => self.endpoint = value.into(),
            "temperature" => self.temperature = value.parse().unwrap_or(0.0),
            "api_prompt_cost" => self.api_prompt_cost = value.parse().unwrap_or(0.0),
            "api_completion_cost" => self.api_completion_cost = value.parse().unwrap_or(0.0),
            "max_history_commands" => {
                self.max_history_commands = value.parse().unwrap_or(20);
            }
            "max_recent_files" => self.max_recent_files = value.parse().unwrap_or(20),
            "man_page_lines" => self.man_page_lines = value.parse().unwrap_or(40),
            "os_name" => self.os_name = value.into(),
            "cache_dir" => self.cache_dir = PathBuf::from(value),
            "cache_size" => self.cache_size = value.parse().unwrap_or(10),
            "log_file" => self.log_file = PathBuf::from(value),
            "reasoning_effort" => self.reasoning_effort = value.into(),
            "json_mode" => {
                self.json_mode = matches!(
                    value.trim().to_ascii_lowercase().as_str(),
                    "true" | "1" | "yes" | "on"
                );
            }
            _ => {}
        }
    }

    /// The key used for the active provider's API key.
    pub fn active_api_key(&self) -> &str {
        match self.provider.to_lowercase().as_str() {
            "anthropic" => &self.anthropic_api_key,
            "groq" => &self.groq_api_key,
            // ollama keys are optional; custom_api_key doubles as its key
            "ollama" => {
                if self.custom_api_key.is_empty() {
                    ""
                } else {
                    &self.custom_api_key
                }
            }
            _ => &self.openai_api_key,
        }
    }

    /// Default endpoint per provider (used when none is configured).
    pub fn default_endpoint(provider: &str) -> &'static str {
        match provider.to_lowercase().as_str() {
            "anthropic" => "https://api.anthropic.com/v1/messages",
            "groq" => "https://api.groq.com/openai/v1/chat/completions",
            "ollama" => "http://localhost:11434/api/chat",
            _ => "https://api.openai.com/v1/chat/completions",
        }
    }

    pub fn endpoint(&self) -> String {
        if self.endpoint.trim().is_empty() {
            Config::default_endpoint(&self.provider).into()
        } else {
            self.endpoint.clone()
        }
    }

    /// Write the default configuration file if it does not exist yet.
    pub fn build_default_file() -> std::io::Result<PathBuf> {
        let path = config_path();
        if path.exists() {
            return Ok(path);
        }
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let home = home_dir();
        let contents = format!(
            "# ~/.autocomplete/config

# OpenAI API Key
openai_api_key: {openai}

# Anthropic API Key
anthropic_api_key: {anthropic}

# Groq API Key
groq_api_key: {groq}

# Custom API Key for Ollama
custom_api_key: {custom}

# Model configuration
provider: openai
model: gpt-4o
temperature: 0.0
endpoint: https://api.openai.com/v1/chat/completions
api_prompt_cost: 0.000005
api_completion_cost: 0.000015

# Max history and recent files
max_history_commands: 20
max_recent_files: 20

# Request timeout in seconds. Local servers (e.g. llama.cpp) can be slow
# to answer long prompts; 600s is a safe default for them.
timeout: 600

# Manual page context: number of lines of `man <command>` included in the
# prompt. Full man pages are large; the first lines carry NAME, SYNOPSIS
# and DESCRIPTION, which is what the model needs.
man_page_lines: 40

# OS name override for the prompt context. When set, this string is shown
# as the operating system instead of /etc/os-release PRETTY_NAME - useful
# when the real distro name would be meaningless to the model.
os_name:

# Cache settings
cache_dir: {home}/.autocomplete/cache
cache_size: 10

# Logging settings
log_file: {home}/.autocomplete/autocomplete.log

# Reasoning control (OpenAI-compatible servers, e.g. llama.cpp).
# Set to none to disable model reasoning for faster completions;
# leave empty to send nothing (default).
reasoning_effort: {reasoning_effort}

# JSON mode (OpenAI-compatible servers).
# When true, request a JSON object via response_format instead of
# forcing a tool call. Useful with servers where forced tool calls
# degrade output (e.g. llama.cpp with reasoning disabled).
json_mode: false",
            reasoning_effort = "",
            openai = env("OPENAI_API_KEY"),
            anthropic = env("ANTHROPIC_API_KEY"),
            groq = env("GROQ_API_KEY"),
            custom = env("LLM_API_KEY"),
            home = home.display(),
        );
        fs::write(&path, contents)?;
        Ok(path)
    }

    /// Set `key: value` in the config file (appends when the key is missing).
    pub fn set(&mut self, key: &str, value: &str) -> std::io::Result<()> {
        let key = normalize_key(key);
        if key.is_empty() {
            eprintln!("Autocomplete.sh - SyntaxError: expected 'autocomplete config set <key> <value>'");
            return Ok(());
        }
        let path = config_path();
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let text = fs::read_to_string(&path).unwrap_or_default();
        let mut replaced = false;
        let mut out = String::with_capacity(text.len() + value.len() + 2);
        for line in text.lines() {
            if let Some((k, _)) = line.split_once(':') {
                if normalize_key(k) == key && !line.trim_start().starts_with('#') {
                    out.push_str(&format!("{key}: {value}\n"));
                    replaced = true;
                    continue;
                }
            }
            out.push_str(line);
            out.push('\n');
        }
        if !replaced {
            if !text.ends_with('\n') && !text.is_empty() {
                out.push('\n');
            }
            out.push_str(&format!("{key}: {value}\n"));
        }
        fs::write(&path, out)?;
        *self = Config::load();
        Ok(())
    }

    pub fn reset(&self) -> std::io::Result<()> {
        let _ = fs::remove_file(config_path());
        Config::build_default_file()?;
        Ok(())
    }
}

fn env(key: &str) -> String {
    std::env::var(key).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_key_works() {
        assert_eq!(normalize_key(" OpenAI-API Key "), "openai_api_key");
        assert_eq!(normalize_key("cache_size"), "cache_size");
    }

    #[test]
    fn default_endpoint_per_provider() {
        assert!(Config::default_endpoint("ollama").starts_with("http://localhost"));
        assert_eq!(
            Config::default_endpoint("anthropic"),
            "https://api.anthropic.com/v1/messages"
        );
    }
}