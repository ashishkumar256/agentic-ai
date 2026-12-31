import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { Activity, Check, CircleAlert, PlugZap, Send, ShieldCheck, X } from "lucide-react";
import "./style.css";

const wsProtocol = window.location.protocol === "https:" ? "wss:" : "ws:";\nconst wsUrl = `${wsProtocol}//${window.location.host}/ws/chat`;

function App() {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState("");
  const [connection, setConnection] = useState("connecting");
  const [busy, setBusy] = useState(false);
  const [approval, setApproval] = useState(null);
  const socket = useRef(null);
  const scroll = useRef(null);
  const pendingApprovalText = useRef("");

  useEffect(() => {
    const ws = new WebSocket(wsUrl);
    socket.current = ws;
    ws.onopen = () => setConnection("connected");
    ws.onclose = () => { setConnection("disconnected"); setBusy(false); setApproval(null); };
    ws.onerror = () => setConnection("error");
    ws.onmessage = (event) => {
      const value = String(event.data);
      let parsed;
      try { parsed = JSON.parse(value); } catch { parsed = null; }
      if (parsed && parsed.error) {
        addMessage("error", parsed.error);
        setBusy(false);
        setApproval(null);
        return;
      }
      if (value.trim() === "Approve this action? [y/n]:") {
        setApproval({ yaml: pendingApprovalText.current });
        pendingApprovalText.current = "";
        return;
      }
      if (value.startsWith("[Status]")) {
        addMessage("status", value.replace(/^\[Status\]\s*/, ""));
      } else if (value.startsWith("[Action:")) {
        addMessage("action", value);
      } else if (value.startsWith("[Agent]")) {
        addMessage("agent", value.replace(/^\[Agent\]\s*/, ""));
      } else if (value.startsWith("[Final:")) {
        addMessage(value.includes("incomplete") ? "error" : "final", value);
        setBusy(false);
      } else if (value === "Please reply y or n.") {
        addMessage("error", "Please use Approve or Reject.");
      } else if (value.startsWith("No approval is pending")) {
        addMessage("status", value);
      } else {
        // The orchestrator sends the approval YAML as a separate text frame.
        pendingApprovalText.current = value;
        addMessage("detail", value);
      }
    };
    return () => ws.close();
  }, []);

  useEffect(() => { scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: "smooth" }); }, [messages, approval]);

  function addMessage(type, text) {
    setMessages((items) => [...items, { id: crypto.randomUUID(), type, text }]);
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
    addMessage(approved ? "status" : "status", approved ? "Approval sent." : "Action rejected.");
    setApproval(null);
  }

  return <div className="shell">
    <header className="topbar">
      <div className="brand"><div className="brand-mark"><Activity size={19}/></div><div><strong>Agentic AI</strong><span>Kubernetes operations assistant</span></div></div>
      <div className={"connection " + connection}><span className="dot"/>{connection}</div>
    </header>
    <main className="workspace">
      <section className="intro"><div className="eyebrow"><ShieldCheck size={14}/> HUMAN-IN-THE-LOOP OPERATIONS</div><h1>How can I help<br/>with your cluster?</h1><p>Describe the outcome you want. Review every proposed change before it is applied.</p></section>
      <section className="chat-panel">
        <div className="panel-heading"><div><strong>Conversation</strong><span>Live execution updates</span></div><div className="endpoint"><PlugZap size={14}/><span>/ws/chat</span></div></div>
        <div className="messages" ref={scroll}>
          {messages.length === 0 && <div className="empty"><div className="empty-icon"><Activity size={22}/></div><strong>Ready when you are</strong><span>Try: “List the Pods in the default namespace.”</span></div>}
          {messages.map((m) => <article key={m.id} className={"message " + m.type}>
            <div className="message-label">{m.type === "user" ? "YOU" : m.type === "agent" ? "AGENT" : m.type === "action" ? "TOOL RESULT" : m.type === "status" ? "EXECUTION" : m.type === "final" ? "COMPLETION" : m.type === "error" ? "ERROR" : "DETAIL"}</div>
            <pre>{m.text}</pre>
          </article>)}
          {approval && <div className="approval"><div className="approval-title"><ShieldCheck size={17}/> Approval required</div><p>Review the proposed operation before allowing the agent to continue.</p><pre>{approval.yaml}</pre><div className="approval-actions"><button className="reject" onClick={() => vote(false)}><X size={16}/> Reject</button><button className="approve" onClick={() => vote(true)}><Check size={16}/> Approve action</button></div></div>}
          {busy && !approval && <div className="working"><span className="spinner"/><span>Agent is working…</span></div>}
        </div>
        <form className="composer" onSubmit={sendMessage}><textarea value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Describe what you want to do in Kubernetes…" rows="2" onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(e); } }}/><button type="submit" disabled={!draft.trim() || busy || connection !== "connected"} aria-label="Send message"><Send size={17}/></button></form>
        <div className="panel-foot"><span><ShieldCheck size={13}/> Changes require your approval</span><span>Enter to send · Shift + Enter for newline</span></div>
      </section>
    </main>
    <footer>Agentic AI <span>·</span> Presentation interface only — execution is handled by the Orchestrator Agent.</footer>
  </div>;
}

createRoot(document.getElementById("root")).render(<App/>);
