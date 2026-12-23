// The Scale and cost page keeps the size picked in its address, so a link can open it at one.
export const SIZE_PARAM = "size";

// The Scale and cost page with this machine type picked, or as it opens when none is given.
export function scaleAt(machineType: string | undefined): string {
  return machineType ? `/sysadmin/scale?${SIZE_PARAM}=${encodeURIComponent(machineType)}` : "/sysadmin/scale";
}
