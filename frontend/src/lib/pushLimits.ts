/** Braze /messages/send limits (see Braze API docs). */
export const PUSH_TITLE_MAX_LEN = 50
export const PUSH_BODY_MAX_LEN = 240
export const BRAZE_RECIPIENTS_PER_BATCH = 50

export function pushBatchCount(recipientCount: number): number {
  if (recipientCount <= 0) return 0
  return Math.ceil(recipientCount / BRAZE_RECIPIENTS_PER_BATCH)
}

export function isPushMessageValid(title: string, body: string): boolean {
  const t = title.trim()
  const b = body.trim()
  return (
    t.length > 0 &&
    b.length > 0 &&
    t.length <= PUSH_TITLE_MAX_LEN &&
    b.length <= PUSH_BODY_MAX_LEN
  )
}

export function pushMessageErrors(title: string, body: string): string[] {
  const errors: string[] = []
  const t = title.trim()
  const b = body.trim()
  if (!t) errors.push('El título es obligatorio.')
  else if (t.length > PUSH_TITLE_MAX_LEN) {
    errors.push(`El título supera ${PUSH_TITLE_MAX_LEN} caracteres.`)
  }
  if (!b) errors.push('El cuerpo es obligatorio.')
  else if (b.length > PUSH_BODY_MAX_LEN) {
    errors.push(`El cuerpo supera ${PUSH_BODY_MAX_LEN} caracteres.`)
  }
  return errors
}
