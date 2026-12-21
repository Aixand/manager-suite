export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | undefined,
    readonly requestId: string | undefined,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "Could not reach Work Manager. Check the server and try again.";
}

export function isVersionConflict(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 412 || error.status === 409 || error.code === "VERSION_CONFLICT")
  );
}

export function isForbidden(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.status === 403 || error.code === "CAPABILITY_REQUIRED")
  );
}

export function unwrap<T>(result: {
  data?: T;
  error?: unknown;
  response: Response;
}): T {
  if (result.data !== undefined) return result.data;
  const { error, response } = result;
  const details =
    typeof error === "object" && error !== null && "error" in error
      ? error.error
      : undefined;
  const message =
    typeof details === "object" &&
    details !== null &&
    "message" in details &&
    typeof details.message === "string"
      ? details.message
      : `Work Manager returned HTTP ${response.status}.`;
  const code =
    typeof details === "object" &&
    details !== null &&
    "code" in details &&
    typeof details.code === "string"
      ? details.code
      : undefined;
  throw new ApiError(
    response.status,
    code,
    response.headers.get("X-Request-ID") ?? undefined,
    message,
  );
}
