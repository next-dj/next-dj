// The parser of a `text/event-stream` body, of a streamed answer and of a live stream.

export type Body = Pick<ReadableStreamDefaultReader<Uint8Array>, "read">;

/** The fields of a stream no event carries, kept up to date as they are read. */
export interface Fields {
  // The last event id, which a return sends back.
  id?: string | undefined;
  // The ms within which a client returns.
  retry?: number;
}

const BREAK = /\r\n?|\n/;

/** Yield the event name and the data of each server-sent event frame of a body. */
export async function* frames(
  body: Body,
  fields: Fields = {},
): AsyncGenerator<[event: string, data: string]> {
  const decoder = new TextDecoder();
  let cr = false;
  let rest = "";
  let name = "";
  let data = "";
  let { id } = fields;
  for (let done = false; !done; ) {
    const read = await body.read();
    done = read.done;
    let text = decoder.decode(read.value, { stream: !done });
    if (cr && text.startsWith("\n")) text = text.slice(1);
    cr = text.endsWith("\r");
    const lines = text.split(BREAK);
    const tail = lines.splice(-1).join("");
    for (const piece of lines) {
      const line = rest + piece;
      rest = "";
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const value =
        colon < 0 ? "" : line.slice(colon + (line[colon + 1] === " " ? 2 : 1));
      if (field === "event") name = value;
      if (field === "data") data += `${value}\n`;
      if (field === "id") id = value;
      if (field === "retry" && /^\d+$/.test(value)) fields.retry = +value;
      if (line !== "") continue;
      // An id counts once its block ended, as a block cut short was never read.
      fields.id = id;
      if (data) yield [name, data.slice(0, -1)];
      name = data = "";
    }
    rest += tail;
  }
}
