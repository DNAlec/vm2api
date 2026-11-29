// Shared boundaries for native and converted requests. Ordinary user prose is
// never inferred to be an instruction unless the operator enables leading mode.
export function protectedPromptSpans(text, inline = true) {
  const spans = []
  const re = inline ? /(`{3,}|~{3,}|`+)/g : /(`{3,}|~{3,})/g
  for (let match; (match = re.exec(text)); ) {
    const delimiter = match[0]
    const start = match.index
    const end = text.indexOf(delimiter, re.lastIndex)
    // An unfinished fence protects the remainder too. Inline code cannot span lines.
    if (delimiter.length < 3 && (end < 0 || text.slice(re.lastIndex, end).includes('\n'))) continue
    const stop = end < 0 ? text.length : end + delimiter.length
    spans.push([start, stop])
    re.lastIndex = stop
  }
  return spans
}

export function mapPromptProse(text, transform, inline = true) {
  let last = 0
  let result = ''
  for (const [start, end] of protectedPromptSpans(text, inline)) {
    result += transform(text.slice(last, start)) + text.slice(start, end)
    last = end
  }
  return result + transform(text.slice(last))
}

export function mapInstructionRegions(text, transform) {
  const spans = protectedPromptSpans(text)
  const tags = /<(\/?)([a-z][a-z0-9_-]*(?:\s+instructions)?)(\s[^>]*|)>/gi
  const stack = []
  const regions = []
  let code = 0
  for (const match of text.matchAll(tags)) {
    while (code < spans.length && spans[code][1] <= match.index) code++
    if (code < spans.length && spans[code][0] <= match.index) continue
    const name = match[2].toLowerCase()
    if (
      !/^(?:system[\w-]*|identity[\w-]*|instructions|user_instructions|permissions\s+instructions|environment_details|agent_instructions|caller-system-context)$/.test(
        name,
      )
    )
      continue
    if (!match[1]) {
      if (!match[0].endsWith('/>')) stack.push({ name, start: match.index, inner: match.index + match[0].length })
    } else if (stack.length) {
      const top = stack[stack.length - 1]
      if (top.name !== name) continue
      stack.pop()
      if (!stack.length && name !== 'caller-system-context') regions.push([top.inner, match.index])
    }
  }
  let last = 0
  let result = ''
  for (const [start, end] of regions) {
    result += text.slice(last, start) + transform(text.slice(start, end))
    last = end
  }
  return result + text.slice(last)
}

export function isPromptTextPart(part, gemini = false) {
  return (
    !!part &&
    typeof part.text === 'string' &&
    !part.signature &&
    !part.thought &&
    !part.thoughtSignature &&
    !part.thought_signature &&
    !part.inlineData &&
    !part.inline_data &&
    !part.fileData &&
    !part.file_data &&
    !part.functionCall &&
    !part.functionResponse &&
    !part.function_call &&
    !part.function_response &&
    ((gemini && part.type == null) || ['text', 'input_text'].includes(part.type))
  )
}

// Freeze at the first assistant/model (or non-message Responses item). The
// last text part of the last opening user turn is always the actual question.
export function leadingPromptParts(messages, gemini = false) {
  const candidates = []
  if (!Array.isArray(messages)) return new Set()
  for (const [index, message] of messages.entries()) {
    if (
      !message ||
      message.role === 'assistant' ||
      message.role === 'model' ||
      (message.type && message.type !== 'message')
    )
      break
    if (message.role !== 'user' && !(gemini && message.role == null)) continue
    if (message.cache_control || message.signature) continue
    const value = gemini ? message.parts : message.content
    // A tool result or signed turn is not an opening injection prefix.
    if (
      Array.isArray(value) &&
      value.some(
        (p) =>
          p?.type === 'tool_result' ||
          p?.functionResponse ||
          p?.function_response ||
          p?.signature ||
          p?.thoughtSignature ||
          p?.thought_signature ||
          p?.cache_control,
      )
    )
      break
    if (typeof value === 'string') candidates.push(`${index}:0`)
    else if (Array.isArray(value))
      value.forEach((part, i) => {
        if (isPromptTextPart(part, gemini)) candidates.push(`${index}:${i}`)
      })
  }
  candidates.pop()
  return new Set(candidates)
}
