import { inject } from "@angular/core";
import { CanActivateFn, Router } from "@angular/router";

import { ModulesService } from "../shared/modules.service";

/**
 * Opens `/security` only when the orchestrator says the security module is
 * on. It waits for that answer, so a reload on a deep link does not bounce.
 * With the module off the visitor lands on the dashboard; the server would
 * answer 404 on every call of the page anyway.
 */
export const securityModuleGuard: CanActivateFn = async () => {
  const modules = inject(ModulesService);
  const router = inject(Router);
  const flags = await modules.load();
  return flags["security"] === true
    ? true
    : router.createUrlTree(["/dashboard"]);
};
