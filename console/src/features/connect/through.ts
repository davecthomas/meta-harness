// Who did something, and the connected app they did it through, when they did not do it in Muxxy, such as
// "ana@example.com, using Claude". app: the name the app gave itself (work.from_app in the planner).
export const through = (who: string, app?: string | null) => (app ? `${who}, using ${app}` : who);
