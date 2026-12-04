import type { AgentToolResult } from "@earendil-works/pi-agent-core";
import type { Message } from "@earendil-works/pi-ai";

export type Profile = "read-only" | "write" | "general";

export interface TaskRequest {
	task: string;
	profile: Profile;
	model?: string;
	thinking?: string;
	cwd?: string;
	/** 上一次运行的 subagent session id 或 `.jsonl` 路径；给了就续跑那个会话而不是新开。 */
	resume?: string;
}

export type SubagentParams = TaskRequest;

export interface ResolvedTaskRequest extends TaskRequest {
	cwd: string;
	tools: string[];
	/** `resume` 解析后的绝对 session 文件路径（能解析到的时候）。 */
	resumePath?: string;
}

export interface UsageStats {
	input: number;
	output: number;
	cacheRead: number;
	cacheWrite: number;
	cost: number;
	contextTokens: number;
	turns: number;
}

export interface TaskResult {
	task: string;
	profile: Profile;
	cwd: string;
	exitCode: number;
	messages: Message[];
	stderr: string;
	usage: UsageStats;
	model?: string;
	stopReason?: string;
	errorMessage?: string;
	/** 这次运行对应的 pi session id，父会话可以拿它续跑。 */
	sessionId?: string;
	/** 该 session 落盘的绝对路径；有它就能 `pi --session <path>` 接着跑。 */
	sessionPath?: string;
}

export type OnUpdate = (partial: AgentToolResult<TaskResult>) => void;
