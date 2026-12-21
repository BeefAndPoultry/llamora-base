//! Model table (port of `_autocomplete_modellist`).
//!
//! The bash original keyed entries with literal tab characters between the
//! provider and the model name; here they are proper records.

#[derive(Debug, Clone, Copy)]
pub struct ModelInfo {
    pub provider: &'static str,
    pub model: &'static str,
    /// Cost per token, in USD.
    pub completion_cost: f64,
    pub prompt_cost: f64,
    pub endpoint: &'static str,
}

pub const OPENAI: &str = "https://api.openai.com/v1/chat/completions";
pub const ANTHROPIC: &str = "https://api.anthropic.com/v1/messages";
pub const GROQ: &str = "https://api.groq.com/openai/v1/chat/completions";
pub const OLLAMA: &str = "http://localhost:11434/api/chat";

pub const MODELS: &[ModelInfo] = &[
    // OpenAI
    ModelInfo { provider: "openai", model: "gpt-4o", completion_cost: 0.0000100, prompt_cost: 0.00000250, endpoint: OPENAI },
    ModelInfo { provider: "openai", model: "gpt-4o-mini", completion_cost: 0.0000060, prompt_cost: 0.00000015, endpoint: OPENAI },
    ModelInfo { provider: "openai", model: "o1", completion_cost: 0.0000600, prompt_cost: 0.00001500, endpoint: OPENAI },
    ModelInfo { provider: "openai", model: "o1-mini", completion_cost: 0.0000440, prompt_cost: 0.00001100, endpoint: OPENAI },
    ModelInfo { provider: "openai", model: "o3-mini", completion_cost: 0.0000440, prompt_cost: 0.00001100, endpoint: OPENAI },
    // Anthropic
    ModelInfo { provider: "anthropic", model: "claude-3-7-sonnet-20250219", completion_cost: 0.0000150, prompt_cost: 0.0000030, endpoint: ANTHROPIC },
    ModelInfo { provider: "anthropic", model: "claude-3-5-sonnet-20241022", completion_cost: 0.0000150, prompt_cost: 0.0000030, endpoint: ANTHROPIC },
    ModelInfo { provider: "anthropic", model: "claude-3-5-haiku-20241022", completion_cost: 0.0000040, prompt_cost: 0.0000008, endpoint: ANTHROPIC },
    // Groq
    ModelInfo { provider: "groq", model: "llama3-8b-8192", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama3-70b-8192", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-3.3-70b-versatile", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-3.1-8b-instant", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-guard-3-8b", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "mixtral-8x7b-32768", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "gemma2-9b-it", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "mistral-saba-24b", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "qwen-2.5-coder-32b", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "deepseek-r1-distill-qwen-32b", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "deepseek-r1-distill-llama-70b-specdec", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-3.3-70b-specdec", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-3.2-1b-preview", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    ModelInfo { provider: "groq", model: "llama-3.2-3b-preview", completion_cost: 0.0, prompt_cost: 0.0, endpoint: GROQ },
    // Ollama
    ModelInfo { provider: "ollama", model: "codellama", completion_cost: 0.0, prompt_cost: 0.0, endpoint: OLLAMA },
];

/// Look up a model by provider + model name (case-insensitive).
pub fn lookup(provider: &str, model: &str) -> Option<&'static ModelInfo> {
    MODELS.iter().find(|m| {
        m.provider.eq_ignore_ascii_case(provider.trim())
            && m.model.eq_ignore_ascii_case(model.trim())
    })
}

/// Menu labels, sorted like the original (`provider<tab>model` sorted).
pub fn menu_labels() -> Vec<String> {
    let mut labels: Vec<String> = MODELS
        .iter()
        .map(|m| format!("{}:\t{}", m.provider, m.model))
        .collect();
    labels.sort();
    labels
}