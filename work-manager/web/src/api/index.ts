import { actorsApi } from "./actors";
import { assignmentsApi } from "./assignments";
import { bulkApi } from "./bulk";
import { createApiClient } from "./client";
import { dependenciesApi } from "./dependencies";
import { eventsApi } from "./events";
import { historyApi } from "./history";
import { knowledgeApi } from "./knowledge";
import { labelsApi } from "./labels";
import { lifecycleApi } from "./lifecycle";
import { listsApi } from "./lists";
import { organizationApi } from "./organization";
import { outcomesApi } from "./outcomes";
import { portabilityApi } from "./portability";
import { recurrencesApi } from "./recurrences";
import { reportsApi } from "./reports";
import { savedViewsApi } from "./savedViews";
import { templatesApi } from "./templates";
import { workApi } from "./work";
import { workspaceApi } from "./workspace";

export type * from "./types";
export { ApiError, errorMessage, isForbidden, isVersionConflict } from "./errors";

export function workManager(credential: string, onUnauthorized?: () => void) {
  const client = createApiClient(credential, onUnauthorized);
  return {
    ...workspaceApi(client),
    ...lifecycleApi(client),
    ...actorsApi(client),
    ...labelsApi(client),
    ...organizationApi(client),
    ...listsApi(client),
    ...assignmentsApi(client),
    ...workApi(client),
    ...dependenciesApi(client),
    ...historyApi(client),
    ...bulkApi(client),
    ...outcomesApi(client),
    ...reportsApi(client),
    ...portabilityApi(client),
    ...savedViewsApi(client),
    ...knowledgeApi(client),
    ...recurrencesApi(client),
    ...templatesApi(client),
    ...eventsApi(client),
  };
}

export type WorkManagerApi = ReturnType<typeof workManager>;
