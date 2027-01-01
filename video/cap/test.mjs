import { session } from "./rec.mjs";
await session("test", async a => { await a.page.goto("http://localhost:8765/#/dashboard"); await a.sleep(1500); await a.move(900, 500, 900); await a.click("#island nav a:nth-child(2)"); await a.sleep(1200); });
