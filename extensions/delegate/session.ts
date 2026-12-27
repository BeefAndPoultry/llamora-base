import { readFileSync, unlinkSync, existsSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { randomUUID } from "node:crypto";
import type { ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { DelegateSession } from "./types.ts";

/**
 * Extracts the final assistant text from a Pi JSONL session file.
 */
export function extractFinalAssistantMessage(jsonlPath: string): string {
    if (!existsSync(jsonlPath)) return "(Delegate session file not found.)";
    const lines = readFileSync(jsonlPath, "utf-8").split("\n").filter(Boolean);

    for (let i = lines.length - 1; i >= 0; i--) {
        try {
            const entry = JSON.parse(lines[i]);
            if (entry.type === "message" && entry.message?.role === "assistant") {
                const content = entry.message.content;
                if (typeof content === "string") return content;
                if (Array.isArray(content)) {
                    const textBlocks = content
                    .filter((b: any) => b.type === "text" && typeof b.text === "string")
                    .map((b: any) => b.text);
                    if (textBlocks.length > 0) return textBlocks.join("\n\n");
                }
            }
        } catch {
            // Skip malformed lines
        }
    }
    return "(Delegate completed without a text response.)";
}

/**
 * Sanitizes a session branch before handing it to a delegated child.
 *
 * Drops assistant tool calls that have no matching toolResult yet (dangling
 * calls). Replaying those would make pi-ai's transformMessages inject a
 * synthetic "No result provided" error result into the child. An assistant
 * turn that is nothing but dangling calls is omitted entirely; a partially
 * stripped turn has its stopReason flipped from "toolUse" to "stop".
 *
 * This logic is load-bearing (a deliberate bug fix) — preserve its behavior.
 */
export function sanitizeBranchEntries(branch: any[]): any[] {
    // Collect toolCallIds that already have a toolResult somewhere in the branch.
    const resolvedToolCallIds = new Set<string>();
    for (const entry of branch) {
        const msg = (entry as any).message;
        if (msg && msg.role === "toolResult" && typeof msg.toolCallId === "string") {
            resolvedToolCallIds.add(msg.toolCallId);
        }
    }

    const sanitizedEntries: any[] = [];
    for (const entry of branch) {
        const msg = (entry as any).message;
        if (msg && msg.role === "assistant" && Array.isArray(msg.content)) {
            // Drop tool calls that have no matching tool result yet. The in-flight
            // delegate tool call (and any other still-pending calls) are dangling at
            // snapshot time; replaying them would make pi-ai's transformMessages
            // inject a synthetic "No result provided" error result into the child.
            const kept = msg.content.filter(
                (block: any) =>
                    !(block && block.type === "toolCall" && !resolvedToolCallIds.has(block.id))
            );
            if (kept.length === 0) {
                // The assistant turn was nothing but dangling tool calls — omit it.
                continue;
            }
            if (kept.length !== msg.content.length) {
                const sanitized = { ...msg, content: kept };
                if (sanitized.stopReason === "toolUse") {
                    sanitized.stopReason = "stop";
                }
                sanitizedEntries.push({ ...entry, message: sanitized });
                continue;
            }
        }
        sanitizedEntries.push(entry);
    }
    return sanitizedEntries;
}

/**
 * Writes a fresh Pi session JSONL file: a session header followed by the
 * (already sanitized) branch entries, one JSON object per line.
 */
export function writeSessionFile(sessionPath: string, header: object, entries: any[]): void {
    const lines = [JSON.stringify(header)];
    for (const entry of entries) {
        lines.push(JSON.stringify(entry));
    }
    writeFileSync(sessionPath, lines.join("\n") + "\n", "utf-8");
}

/**
 * Snapshots the child's session: writes a fresh Pi JSONL session file (header
 * plus, when forking, the sanitized parent branch) and returns a cleanup
 * function that removes it. The parent reads the child's final response back
 * out of this file after the child exits.
 */
export function createDelegateSession(inheritContext: boolean, ctx: ExtensionContext): DelegateSession {
    const delegateId = randomUUID();
    const sessionPath = join(tmpdir(), `pi-delegate-${delegateId}.jsonl`);
    const header = {
        type: "session",
        version: 3,
        id: delegateId,
        timestamp: new Date().toISOString(),
        cwd: process.cwd(),
    };
    const branchEntries = inheritContext
    ? sanitizeBranchEntries(ctx.sessionManager.getBranch())
    : [];
    writeSessionFile(sessionPath, header, branchEntries);
    return {
        delegateId,
        sessionPath,
        cleanup: () => {
            try {
                if (existsSync(sessionPath)) unlinkSync(sessionPath);
            } catch {
                // Ignore cleanup errors
            }
        },
    };
}