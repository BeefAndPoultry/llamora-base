import { spawn } from "node:child_process";
import type { RunChildOptions } from "./types.ts";

/**
 * Formats a concise human-readable line from a Pi --mode json event.
 */
export function formatEventLine(event: any): string | null {
    if (!event || typeof event !== "object") return null;

    switch (event.type) {
        case "turn_start":
            return "🧠 Thinking...";
        case "tool_execution_start": {
            const args = event.args ? JSON.stringify(event.args) : "";
            const maxLen = 120;
            const preview = args.length > maxLen ? args.slice(0, maxLen-3) + "..." : args;
            return `⚙ ${event.toolName}(${preview})`;
        }
        case "tool_execution_end":
            return event.isError
            ? `✖ ${event.toolName} failed`
            : `✔ ${event.toolName} done`;
        case "message_end": {
            if (event.message?.role === "assistant" && Array.isArray(event.message.content)) {
                const text = event.message.content
                .filter((b: any) => b.type === "text")
                .map((b: any) => b.text.trim())
                .join(" ");
                if (text) {
                    const maxLen = 120;
                    return `💬 ${text.length > maxLen ? text.slice(0, maxLen-3) + "..." : text}`;
                }
            }
            return null;
        }
        case "agent_end":
            return "■ Delegate finished.";
        default:
            return null;
    }
}

/**
 * Spawns the delegated `pi` child process and streams its JSON events, invoking
 * onLog for each formatted event line, onStreamText for text deltas, and
 * onUpdate for every formatted line. Resolves with the child's exit code.
 */
export function runChildProcess(opts: RunChildOptions): Promise<number> {
    const { childCommand, childArgs, cwd, env, signal, onLog, onStreamText, onUpdate } = opts;
    return new Promise((resolve, reject) => {
        const child = spawn(childCommand, childArgs, {
            cwd,
            env,
            stdio: ["ignore", "pipe", "pipe"],
        });

        const onAbort = () => {
            child.kill("SIGTERM");
        };
        signal?.addEventListener("abort", onAbort, { once: true });

        let stdoutBuffer = "";
        child.stdout.on("data", (chunk: Buffer) => {
            stdoutBuffer += chunk.toString("utf-8");
            const lines = stdoutBuffer.split("\n");
            stdoutBuffer = lines.pop() ?? "";

            for (const line of lines) {
                if (!line.trim()) continue;
                try {
                    const evt = JSON.parse(line);
                    if (
                        evt.type === "message_update" &&
                        evt.assistantMessageEvent?.type === "text_delta"
                    ) {
                        onStreamText?.(evt.assistantMessageEvent.delta ?? "");
                    } else {
                        const formatted = formatEventLine(evt);
                        if (formatted) {
                            onLog?.(formatted);
                            onUpdate?.({ content: [{ type: "text", text: formatted }], details: {} });
                        }
                    }
                } catch {
                    // Non-JSON line
                }
            }
        });

        let stderrOutput = "";
        child.stderr.on("data", (chunk: Buffer) => {
            stderrOutput += chunk.toString("utf-8");
        });

        child.on("error", (err) => {
            signal?.removeEventListener("abort", onAbort);
            reject(err);
        });

        child.on("close", (code) => {
            signal?.removeEventListener("abort", onAbort);
            if (code !== 0 && stderrOutput.trim()) {
                onLog?.(`Stderr: ${stderrOutput.trim()}`);
            }
            resolve(code ?? 0);
        });
    });
}