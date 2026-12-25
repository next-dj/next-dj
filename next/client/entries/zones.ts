// The entry point of next.zones.min.js, the zone re-GETs and the poller, fetched for the
// first refresh, stream or poll zone of a page.

import { createZones } from "../zones";

window.Next._extend("zones", () => createZones, __BUILD__);
