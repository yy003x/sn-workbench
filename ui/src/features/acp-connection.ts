type Params = Record<string, unknown>;
type Response = { result?: Params; error?: { message: string } };

export class AcpConnection {
  private socket: WebSocket;
  private serial = 0;
  private pending = new Map<number, (reply: Response) => void>();
  readonly ready: Promise<void>;

  constructor(url: URL, notify: (method: string, params: Params, id?: string) => void, closed: () => void) {
    this.socket = new WebSocket(url);
    this.ready = new Promise((resolve, reject) => {
      this.socket.onopen = () => resolve();
      this.socket.onerror = () => reject(new Error("连接工作台失败"));
      this.socket.onclose = () => {
        const error = { message: "连接已断开，可重新加载任务会话" };
        reject(new Error(error.message));
        for (const complete of this.pending.values()) complete({ error });
        this.pending.clear();
        closed();
      };
    });
    this.socket.onmessage = ({ data }) => {
      const msg = JSON.parse(data);
      if (msg.method) notify(msg.method, msg.params, msg.id);
      else {
        if (typeof msg.id === "string" && msg.error) notify("_workbench/control_error", msg.error, msg.id);
        this.pending.get(msg.id)?.(msg);
        this.pending.delete(msg.id);
      }
    };
  }

  async request(method: string, params: Params): Promise<Params> {
    await this.ready;
    if (this.socket.readyState !== WebSocket.OPEN) throw new Error("会话连接已断开");
    const id = ++this.serial;
    return new Promise((resolve, reject) => {
      this.pending.set(id, reply => reply.error ? reject(new Error(reply.error.message)) : resolve(reply.result || {}));
      this.socket.send(JSON.stringify({ jsonrpc: "2.0", id, method, params }));
    });
  }

  answer(id: string, optionId: string) {
    this.socket.send(JSON.stringify({ jsonrpc: "2.0", id, result: { outcome: { outcome: "selected", optionId } } }));
  }

  close() { this.socket.close(); }
}
