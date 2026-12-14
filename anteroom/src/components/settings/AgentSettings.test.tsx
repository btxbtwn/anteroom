import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AgentConnectionStatus, McpAccessToken } from "../../api/agentConnection";
import { AgentSettings } from "./AgentSettings";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({
  useQuery,
  useMutation,
}));

const status: AgentConnectionStatus = {
  hosted: false,
  installed: true,
  on_path: true,
  path: "/usr/local/bin/anteroom",
  version: "9.9.9",
  version_error: null,
  base_url: "http://127.0.0.1:4318",
  mcp_url: "http://127.0.0.1:4318/api/mcp",
  remote_base_url: "https://mac.tail.ts.net:9444",
  login_command: "anteroom auth login --alias local --base-url http://127.0.0.1:4318",
  remote_login_command: "anteroom auth login --alias studio --base-url https://mac.tail.ts.net:9444",
  install_command: null,
  hint: null,
  remote_clients: [
    {
      id: "claude",
      label: "Claude",
      where: "Claude → Settings → Connectors → Add custom connector",
      snippet: "Server URL: http://127.0.0.1:4318/api/mcp\nHeader: Authorization: Bearer <your-token>",
      command: "claude mcp add --transport http anteroom http://127.0.0.1:4318/api/mcp --header \"Authorization: Bearer <your-token>\"",
      prompt: "Set up Claude over Streamable HTTP.",
    },
    {
      id: "chatgpt",
      label: "Codex / ChatGPT",
      where: "Merge this into the Codex config.toml.",
      snippet: '[mcp_servers.anteroom]\nurl = "http://127.0.0.1:4318/api/mcp"',
      command: null,
      prompt: "Set up Codex over Streamable HTTP.",
    },
    {
      id: "antigravity",
      label: "Google Antigravity",
      where: "Antigravity IDE → MCP Servers → Manage MCP Servers",
      snippet: '{"mcpServers": {"anteroom": {"serverUrl": "http://127.0.0.1:4318/api/mcp"}}}',
      command: null,
      prompt: "Set up Google Antigravity over Streamable HTTP.",
    },
    {
      id: "generic",
      label: "Other MCP clients",
      where: "Use your client's setup format for a Streamable HTTP MCP server.",
      snippet: "Server URL: http://127.0.0.1:4318/api/mcp",
      command: null,
      prompt: "Set up Anteroom over Streamable HTTP using your MCP client.",
    },
  ],
  clients: [
    {
      id: "cursor",
      label: "Cursor",
      where: "Cursor → Settings → MCP",
      snippet: '{\n  "mcpServers": { "anteroom": { "command": "anteroom", "args": ["mcp", "serve"] } }\n}',
      command: null,
      prompt: "Set up Cursor over local stdio.",
    },
    {
      id: "claude-desktop",
      label: "Claude Desktop",
      where: "Claude Desktop → Settings → Developer",
      snippet: '{\n  "mcpServers": { "anteroom": { "command": "anteroom", "args": ["mcp", "serve"] } }\n}',
      command: null,
      prompt: "Set up Claude Desktop over local stdio.",
    },
    {
      id: "claude-code",
      label: "Claude Code",
      where: "Run the command in a terminal",
      snippet: '{\n  "mcpServers": { "anteroom": { "command": "anteroom", "args": ["mcp", "serve"] } }\n}',
      command: "claude mcp add --transport stdio anteroom -- anteroom mcp serve",
      prompt: "Set up Claude Code over local stdio.",
    },
  ],
};

function mockQueries(agentData: AgentConnectionStatus, tokens: McpAccessToken[] = []) {
  useQuery.mockImplementation((opts: { queryKey?: unknown[] }) => {
    if (opts?.queryKey?.[0] === "settings-mcp-tokens") {
      return { data: { tokens }, isPending: false, error: null, refetch: vi.fn() };
    }
    return { data: agentData, isPending: false, error: null };
  });
}

beforeEach(() => {
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false, data: null, error: null });
  mockQueries(status);
});

describe("Agent settings", () => {
  it("shows seller-first copy, permissions before endpoint, command, addresses, and client snippets", () => {
    const html = renderToStaticMarkup(<AgentSettings />);
    expect(html).toContain("Let an AI app work in Anteroom");
    expect(html).not.toContain("Remote MCP server");
    expect(html).not.toContain("Streamable HTTP endpoint");
    expect(html).not.toContain("HTTP client setup");
    expect(html).toContain("App setup");
    expect(html).toContain("Server address");
    expect(html.indexOf("Access tokens")).toBeLessThan(html.indexOf("Server address"));
    expect(html).toContain("http://127.0.0.1:4318/api/mcp");
    expect(html).toContain("Claude");
    expect(html).toContain("ChatGPT");
    for (const client of [...(status.remote_clients ?? []), ...status.clients]) {
      expect(html).toContain(`aria-label="Copy setup prompt for ${client.label}"`);
    }
    expect(html).toContain("Access tokens");
    expect(html).toContain("anteroom command");
    expect(html).toContain("Installed and on your PATH, version 9.9.9.");
    expect(html).toContain("9.9.9");
    expect(html).toContain("/usr/local/bin/anteroom");
    expect(html).toContain("http://127.0.0.1:4318");
    expect(html).toContain("anteroom auth login --alias local --base-url http://127.0.0.1:4318");
    expect(html).toContain("https://mac.tail.ts.net:9444");
    expect(html).toContain("Test connection");
    expect(html).toContain("Cursor");
    expect(html).toContain("Claude Desktop");
    expect(html).toContain("Claude Code");
    expect(html).toContain("claude mcp add --transport stdio anteroom -- anteroom mcp serve");
    expect(html).toContain("mcp&quot;, &quot;serve");
    expect(html).not.toContain("pip install -e");
  });

  it("shows the install command when the CLI is missing", () => {
    mockQueries({
      ...status,
      installed: false,
      on_path: false,
      path: null,
      version: null,
      install_command: "pip install -e .",
      hint: "From the anteroom folder, with its virtualenv active, run the install command. Then reopen this page.",
      remote_base_url: null,
      remote_login_command: null,
    });
    const html = renderToStaticMarkup(<AgentSettings />);
    expect(html).toContain("Not installed.");
    expect(html).toContain("pip install -e .");
    expect(html).toContain("reopen this page");
  });

  it("renders hosted remote MCP controls and active tokens without local Mac CLI instructions", () => {
    mockQueries(
      {
        ...status,
        hosted: true,
        installed: false,
        on_path: false,
        path: null,
        version: null,
        base_url: "https://myanteroom.com",
        mcp_url: "https://myanteroom.com/api/mcp",
        remote_base_url: null,
        login_command: "",
        remote_login_command: null,
        clients: [],
      },
      [
        {
          id: "tok_1",
          name: "Claude Desktop",
          token_prefix: "arm_abc12345",
          created_at: "2026-11-20T12:00:00Z",
          last_used_at: null,
          expires_at: null,
          revoked_at: null,
          permissions: { listings: "write", analytics: "read", attention: "none", marketplaces: "publish" },
          active: true,
        },
      ],
    );
    const html = renderToStaticMarkup(<AgentSettings />);
    expect(html).toContain('aria-label="Claude Desktop Marketplaces access"');
    expect(html).toContain("Publish, update and delist");
    expect(html).toContain("https://myanteroom.com/api/mcp");
    expect(html).toContain('aria-label="Claude Desktop Listings access"');
    expect(html).toContain("Read and write");
    expect(html).toContain('aria-label="Claude Desktop Needs Attention access"');
    expect(html).toContain("No access");
    expect(html).toContain("Claude Desktop");
    expect(html).toContain("arm_abc12345");
    expect(html).not.toContain(">Active<");
    expect(html).toContain("ChatGPT");
    expect(html).toContain("Copy setup prompt for Google Antigravity");
    expect(html).toContain("Copy setup prompt for Other MCP clients");
    expect(html).not.toContain("Copy setup prompt for Cursor");
  });

  it("lets the seller choose a new token's access, starting at read only", () => {
    const html = renderToStaticMarkup(<AgentSettings />);
    expect(html).toContain('aria-label="New token Listings access"');
    expect(html).toContain('aria-label="New token Analytics access"');
    expect(html).toContain('aria-label="New token Needs Attention access"');
    expect(html).not.toContain("Read and write");
  });

  it("shows Read and write when a token has analytics write access", () => {
    mockQueries(status, [
      {
        id: "tok_analytics_write",
        name: "Bookkeeper",
        token_prefix: "arm_book1234",
        created_at: "2026-11-20T12:00:00Z",
        last_used_at: null,
        expires_at: null,
        revoked_at: null,
        permissions: { listings: "read", analytics: "write", attention: "read", marketplaces: "none" },
        active: true,
      },
    ]);
    const html = renderToStaticMarkup(<AgentSettings />);
    const trigger = html.split('aria-label="Bookkeeper Analytics access"')[1] ?? "";
    expect(trigger.slice(0, trigger.indexOf("</button>"))).toContain("Read and write");
  });

  it("starts a new token with no marketplace actions, and says what each level allows", () => {
    const html = renderToStaticMarkup(<AgentSettings />);
    const trigger = html.split('aria-label="New token Marketplaces access"')[1] ?? "";
    expect(trigger.slice(0, trigger.indexOf("</button>"))).toContain("No access");
    expect(html).not.toContain("Publish, update and delist</span>");
    expect(html).toContain("saves private marketplace drafts");
    expect(html).toContain("lists, sends saved edits to live listings and delists");
    expect(html).not.toContain("can never publish");
  });
});
