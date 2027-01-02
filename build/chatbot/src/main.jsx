import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Activity, Check, ChevronDown, ChevronUp, PlugZap, Send, ShieldCheck, Trash2, Unplug, X } from "lucide-react";
import "./style.css";

// The Agent's legacy text protocol wraps MCP output in an [Action: ... Result: ...] frame.
// Decode the JSON envelope and the common singleton MCP text-content wrapper for display.
function formatActionFrame(frame) {
  const header = frame.match(/^\[Action:\s*(\d+),\s*Status:\s*([^,\]]+),\s*Result:\s*/);
  if (!header) return frame;

  let resultText = frame.slice(header[0].length).trim();
  if (resultText.endsWith("]")) resultText = resultText.slice(0, -1).trimEnd();

  try {
    let result = JSON.parse(resultText);
    for (let depth = 0; depth < 3 && Array.isArray(result) && result.length === 1 && typeof result[0] === "string"; depth += 1) {
      try { result = JSON.parse(result[0]); } catch { break; }
    }
    return "[Action: " + header[1] + ", Status: " + header[2].trim() + "]\n" + JSON.stringify(result, null, 2);
  } catch {
    return frame;
  }
}

function formatApprovalPayload(payload) {
  const args = payload.arguments && typeof payload.arguments === "object" ? payload.arguments : {};
  const manifest = typeof args.manifest === "string" ? args.manifest : null;
  const heading = "Step: " + payload.step + " · Tool: " + payload.tool;
  if (manifest !== null) {
    return heading + "\nArguments:\nmanifest:\n" +
      manifest.replace(/\r\n/g, "\n").replace(/\r/g, "\n")
        .split("\n").map((line) => "  " + line).join("\n");
  }
  return heading + "\nArguments:\n" + JSON.stringify(args, null, 2);
}

function formatApprovalDetail(frame) {
  const header = frame.match(/^step:\s*(\d+)\s+tool:\s*([^\s]+)\s+arguments:\s*/i);
  if (!header || !/apply_manifest/i.test(header[2])) return frame;

  const manifestMatch = frame.slice(header[0].length).match(/\bmanifest:\s*("(?:\\.|[^"\\])*")/s);
  if (!manifestMatch) return frame;

  try {
    let manifest;
    try {
      manifest = JSON.parse(manifestMatch[1]);
    } catch {
      // Recover common escaped-text frames even if a serializer inserted a slash
      // before indentation whitespace; preserve other unknown escapes.
      manifest = manifestMatch[1].slice(1, -1)
        .replace(/\\r\\n/g, "\n")
        .replace(/\\n/g, "\n")
        .replace(/\\r/g, "\n")
        .replace(/\\\\(["\\])/g, "$1")
        .replace(/\\[ \t]+(?=[A-Za-z_])/g, "\n");
    }
    if (typeof manifest !== "string" || !manifest.includes("\n")) return frame;
    const yaml = manifest.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    return "Step: " + header[1] + " · Tool: " + header[2] + "\nArguments:\nmanifest:\n" +
      yaml.split("\n").map((line) => "  " + line).join("\n");
  } catch {
    return frame;
  }
}

function renderInlineMarkdown(value, keyPrefix) {
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  return value.split(pattern).filter(Boolean).map((part, index) => {
    const key = keyPrefix + "-" + index;
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={key}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code className="inline-code" key={key}>{part.slice(1, -1)}</code>;
    if (part.startsWith("*") && part.endsWith("*")) return <em key={key}>{part.slice(1, -1)}</em>;
    return <React.Fragment key={key}>{part}</React.Fragment>;
  });
}

function splitTaskPlan(value) {
  const text = String(value);
  const match = text.match(/^\s*(?:#{1,6}\s*)?\*\*Task Plan\*\*\s*\n([\s\S]*?)(?:\n\s*---{3,}\s*\n|\s*$)/i);
  if (!match) return null;
  const taskPlan = match[1].trim();
  const remainder = text.slice(match[0].length).trim();
  return { taskPlan, remainder };
}

function renderMarkdown(value) {
  const lines = String(value).split("\n");
  const blocks = [];
  let paragraph = [];
  let codeLines = [];
  let inCode = false;
  let codeLanguage = "";

  const flushParagraph = () => {
    if (paragraph.length) {
      blocks.push(<div className="markdown-paragraph" key={"p-" + blocks.length}>
        {paragraph.map((line, index) => <React.Fragment key={index}>
          {index > 0 && <br/>}{renderInlineMarkdown(line, "line-" + index)}
        </React.Fragment>)}
      </div>);
      paragraph = [];
    }
  };

  lines.forEach((line) => {
    if (line.trimStart().startsWith("```")) {
      if (!inCode) {
        flushParagraph();
        inCode = true;
        codeLanguage = line.trim().slice(3).trim();
        codeLines = [];
      } else {
        blocks.push(<pre className="markdown-code" key={"code-" + blocks.length}>
          {codeLanguage && <span className="code-language">{codeLanguage}</span>}
          <code>{codeLines.join("\n")}</code>
        </pre>);
        inCode = false;
        codeLanguage = "";
      }
    } else if (inCode) {
      codeLines.push(line);
    } else if (line === "") {
      flushParagraph();
    } else {
      paragraph.push(line);
    }
  });
  if (inCode) {
    blocks.push(<pre className="markdown-code" key={"code-" + blocks.length}><code>{codeLines.join("\n")}</code></pre>);
  }
  flushParagraph();
  return blocks;
}

function MessageCard({ message }) {
  const [expanded, setExpanded] = useState(false);
  const lineCount = String(message.text).split("\n").length;
  const isLong = lineCount > 20;
  return <article className={"message " + message.type}>
    <div className="message-header">
      <div className="message-label">{message.type === "user" ? "YOU" : message.type === "agent" ? "AGENT" : message.type === "action" ? "TOOL RESULT" : message.type === "status" ? "CONNECTION / EXECUTION" : message.type === "final" ? "AGENT RESPONSE" : message.type === "input" ? "INPUT" : message.type === "tasks" ? "TASK PLAN" : message.type === "error" ? "ERROR" : "DETAIL"}</div>
      <time className="message-time" dateTime={new Date(message.timestamp).toISOString()} title={new Date(message.timestamp).toLocaleString()}>{new Date(message.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false })}</time>
    </div>
    <div className="message-content">
      <div className={"message-body" + (isLong ? (expanded ? " expanded" : " collapsed") : "")}>
        {renderMarkdown(message.text)}
        {isLong && <button
          className="expand-message"
          onClick={() => setExpanded((value) => !value)}
          aria-label={expanded ? "Collapse message" : "Expand message"}
          title={expanded ? "Collapse" : "Expand"}
        >
          {expanded ? <ChevronUp size={15}/> : <ChevronDown size={15}/>}
        </button>}
      </div>
    </div>
  </article>;
}

function App() {
  const [endpoint, setEndpoint] = useState("");
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [connection, setConnection] = useState("disconnected");
  const [busy, setBusy] = useState(false);
  const [approval, setApproval] = useState(null);
  const socket = useRef(null);
  const scroll = useRef(null);
  const pendingApprovalText = useRef("");

  useEffect(() => {
    scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: "smooth" });
  }, [messages, approval]);

  useEffect(() => () => {
    socket.current?.close(1000, "UI closed");
  }, []);

  function createMessageId() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    if (globalThis.crypto?.getRandomValues) {
      const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      return [...bytes].map((byte, index) => `${[4, 6, 8, 10].includes(index) ? "-" : ""}${byte.toString(16).padStart(2, "0")}`).join("");
    }
    return `message-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function addMessage(type, text) {
    setMessages((items) => [...items, { id: createMessageId(), type, text, timestamp: Date.now() }]);
  }

  function connect() {
    const target = endpoint.trim();
    let parsed;
    try {
      parsed = new URL(target);
      if (!["ws:", "wss:"].includes(parsed.protocol)) throw new Error("Use a ws:// or wss:// URL.");
    } catch (error) {
      addMessage("error", error.message || "Enter a valid WebSocket URL.");
      return;
    }

    socket.current?.close(1000, "Reconnecting");
    setConnection("connecting");
    setBusy(false);
    setApproval(null);
    pendingApprovalText.current = "";

    const ws = new WebSocket(parsed.toString());
    socket.current = ws;
    ws.onopen = () => {
      if (socket.current === ws) {
        setConnection("connected");
        addMessage("status", `Connected to ${parsed.host}`);
      }
    };
    ws.onclose = (event) => {
      if (socket.current === ws) {
        setConnection("disconnected");
        setBusy(false);
        setApproval(null);
        addMessage("status", event.wasClean ? "Connection closed." : "Connection lost. Reconnect to continue.");
      }
    };
    ws.onerror = () => {
      if (socket.current === ws) setConnection("error");
    };
    ws.onmessage = (event) => {
      if (socket.current !== ws) return;
      const value = typeof event.data === "string" ? event.data : "[Received a non-text WebSocket frame]";
      let parsedMessage;
      try { parsedMessage = JSON.parse(value); } catch { parsedMessage = null; }

      if (parsedMessage && parsedMessage.error) {
        addMessage("error", String(parsedMessage.error));
        setBusy(false);
        setApproval(null);
      } else if (parsedMessage && parsedMessage.type === "approval_required") {
        // Keep the resource manifest inside its single approval card; do not
        // render a duplicate detail message for the same resource.
        pendingApprovalText.current = formatApprovalPayload(parsedMessage);
      } else if (value.trim() === "Approve this action? [y/n]:") {
        setApproval({ yaml: pendingApprovalText.current });
        pendingApprovalText.current = "";
      } else if (value.startsWith("[Status]")) {
        addMessage("status", value.replace(/^\[Status\]\s*/, ""));
      } else if (value.startsWith("[Action:")) {
        addMessage("action", formatActionFrame(value));
      } else if (value.startsWith("[Agent]")) {
        const content = value.replace(/^\[Agent\]\s*/, "");
        const split = splitTaskPlan(content);
        if (split) {
          addMessage("tasks", split.taskPlan);
          if (split.remainder) addMessage("status", split.remainder);
        } else {
          addMessage("agent", content);
        }
      } else if (value.startsWith("[Tasks]")) {
        let taskText = value.replace(/^\[Tasks\]\s*/, "");
        try {
          const plan = JSON.parse(taskText);
          const overview = typeof plan.overview === "string" ? plan.overview.trim() : "";
          const tasks = Array.isArray(plan.tasks) ? plan.tasks : [];
          taskText = (overview ? overview + (tasks.length ? "\n\nExecution steps:\n" : "") : "") +
            tasks.map((task, index) => (index + 1) + ". " + task.title).join("\n");
        } catch { /* Keep malformed task payload visible. */ }
        addMessage("tasks", taskText || "No tasks were provided.");
      } else if (value.startsWith("[Input]")) {
        addMessage("input", value.replace(/^\[Input\]\s*/, ""));
        setBusy(false);
      } else if (value.startsWith("[Final:")) {
        const split = splitTaskPlan(value);
        if (split) {
          addMessage("tasks", split.taskPlan);
          if (split.remainder) addMessage(value.includes("incomplete") ? "error" : "final", split.remainder);
        } else {
          addMessage(value.includes("incomplete") ? "error" : "final", value);
        }
        setBusy(false);
      } else if (value === "Please reply y or n.") {
        addMessage("error", "The Agent expects an approval response of y or n.");
      } else if (value.startsWith("No approval is pending")) {
        addMessage("status", value);
      } else {
        // The current Agent contract sends approval details in a text frame
        // immediately before its approval prompt.
        pendingApprovalText.current = formatApprovalDetail(value);
      }
    };
  }

  function disconnect() {
    socket.current?.close(1000, "Disconnected by user");
    socket.current = null;
    setConnection("disconnected");
    setBusy(false);
    setApproval(null);
  }

  function clearChat() {
    setMessages([]);
    setDraft("");
    setApproval(null);
    pendingApprovalText.current = "";
  }

  function sendMessage(event) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || socket.current?.readyState !== WebSocket.OPEN || busy) return;
    socket.current.send(JSON.stringify({ message }));
    addMessage("user", message);
    setDraft("");
    setBusy(true);
    setApproval(null);
  }

  function vote(approved) {
    if (socket.current?.readyState !== WebSocket.OPEN) return;
    socket.current.send(approved ? "y" : "n");
    addMessage("status", approved ? "✅ Approved" : "❌ Rejected");
    setApproval(null);
  }

  return <div className="shell">
    <header className="topbar">
      <div className="brand"><div className="brand-mark"><Activity size={19}/></div><div><strong>WebSocket Chat Client</strong><span>Independent Agent API consumer</span></div></div>
      <div className={"connection " + connection}><span className="dot"/>{connection}</div>
    </header>
    <main className="workspace">
      <section className="intro"><div className="eyebrow"><ShieldCheck size={14}/> AGENT API CLIENT</div><h1>Connect to your<br/>Agent service</h1><p>The UI owns the conversation experience. The Agent owns reasoning and execution.</p></section>
      <section className="chat-panel">
        <div className="connection-form">
          <label htmlFor="agent-endpoint">Agent WebSocket endpoint</label>
          <div className="endpoint-controls">
            <input id="agent-endpoint" value={endpoint} onChange={(event) => setEndpoint(event.target.value)} placeholder="ws://localhost:30900/ws/chat" spellCheck="false" />
            {connection === "connected" || connection === "connecting" ? <button className="disconnect-button" onClick={disconnect}><Unplug size={15}/> Disconnect</button> : <button onClick={connect} disabled={!endpoint.trim()}><PlugZap size={15}/> Connect</button>}
          </div>
          <span className="connection-help">Use a WebSocket URL reachable from this browser. HTTPS pages require wss://.</span>
        </div>
        <div className="panel-heading"><div><strong>Conversation</strong><span>One connection · multiple requests</span></div><div className="heading-actions"><div className="endpoint"><PlugZap size={14}/><span>WebSocket</span></div><button className="clear-button" onClick={clearChat} disabled={messages.length === 0 && !approval}><Trash2 size={14}/> Clear chat</button></div></div>
        <div className="messages" ref={scroll}>
          {messages.length === 0 && <div className="empty"><div className="empty-icon"><Activity size={22}/></div><strong>Ready when you are</strong><span>Connect to an Agent endpoint to begin.</span></div>}
          {messages.map((m) => <MessageCard key={m.id} message={m}/>)} 
          {approval && <div className="approval"><div className="approval-title"><ShieldCheck size={17}/> Approval required</div><p>Review the proposed operation before allowing the Agent to continue.</p><pre>{approval.yaml}</pre><div className="approval-actions"><button className="reject" onClick={() => vote(false)}>❌ Reject</button><button className="approve" onClick={() => vote(true)}>✅ Approve</button></div></div>}
          {busy && !approval && <div className="working"><span className="spinner"/><span>Waiting for Agent response…</span></div>}
        </div>
        <form className="composer" onSubmit={sendMessage}><textarea value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Send a message to the connected Agent…" rows="2" onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(e); } }}/><button type="submit" disabled={!draft.trim() || busy || connection !== "connected"} aria-label="Send message"><Send size={17}/></button></form>
        <div className="panel-foot"><span><ShieldCheck size={13}/> Approval handling follows the connected Agent's current text-frame contract</span><span>Enter to send · Shift + Enter for newline</span></div>
      </section>
    </main>
    <footer>WebSocket Chat Client <span>·</span> Presentation and connection management only.</footer>
  </div>;
}

createRoot(document.getElementById("root")).render(<App/>);
