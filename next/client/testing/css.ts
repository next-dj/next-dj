function escape(value: string): string {
  const first = value.charCodeAt(0);
  let escaped = "";
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    const char = value.charAt(index);
    const digit = code >= 0x30 && code <= 0x39;
    if (code === 0) escaped += "�";
    else if (
      (code >= 1 && code <= 0x1f) ||
      code === 0x7f ||
      (index === 0 && digit) ||
      (index === 1 && digit && first === 0x2d)
    )
      escaped += `\\${code.toString(16)} `;
    else if (index === 0 && value.length === 1 && code === 0x2d) escaped += `\\${char}`;
    else if (
      code >= 0x80 ||
      code === 0x2d ||
      code === 0x5f ||
      digit ||
      /[a-z]/i.test(char)
    )
      escaped += char;
    else escaped += `\\${char}`;
  }
  return escaped;
}

// A browser reads any value as a string, one off the wire that is none included.
Object.assign(globalThis, {
  CSS: { escape: (value: unknown) => escape(String(value)) },
});
