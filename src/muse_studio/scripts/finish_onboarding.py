if __import__("os").environ.get("STUDIO_LANE_MODE") == "1":  # M3 lane guard: a lane sends only through pool_runner
    __import__("sys").stderr.write("RUNTIME_LANE_ENTRY_REFUSED: finish_onboarding.py\n"); raise SystemExit(7)

import asyncio
from pathlib import Path
from playwright.async_api import async_playwright

try:
    from muse_studio.core.muse_onboarding import onboarding_state, onboarding_variant
except ImportError:
    from core.muse_onboarding import onboarding_state, onboarding_variant


async def finish_onboarding(acc_id):
    pw = await async_playwright().start()
    profile_dir = Path(rf"D:\Muse\muse_studio\data\profiles\{acc_id}")
    context = await pw.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        headless=True,
        args=["--no-first-run", "--no-default-browser-check"]
    )
    page = context.pages[0] if context.pages else await context.new_page()
    await page.goto("https://muse.ai", timeout=45000, wait_until="domcontentloaded")
    await asyncio.sleep(4)

    for _ in range(5):
        body_text = await page.locator("body").inner_text() or ""
        if onboarding_state(body_text) != "pending":
            break
        variant = onboarding_variant(body_text)
        if variant == "call_me":
            muse_chip = page.get_by_role("button", name="Muse", exact=True).first
            if await muse_chip.count() > 0 and await muse_chip.is_visible():
                await muse_chip.click()
                print(f"[+] [{acc_id}] Clicked exact 'Muse' onboarding chip.")
                await asyncio.sleep(4)
                continue
            chat_box = page.locator('textarea, input[placeholder*="Message" i], [contenteditable="true"]').first
            if await chat_box.count() > 0 and await chat_box.is_visible():
                await chat_box.click()
                await chat_box.fill("Muse")
                await asyncio.sleep(1)
                await page.keyboard.press("Enter")
                await asyncio.sleep(4)
                continue
        else:
            chat_box = page.locator('textarea, input[placeholder*="Message" i], [contenteditable="true"]').first
            if await chat_box.count() > 0 and await chat_box.is_visible():
                await chat_box.click()
                await chat_box.fill("Director")
                await asyncio.sleep(1)
                await page.keyboard.press("Enter")
                await asyncio.sleep(4)
                continue
        break

    print(f"[+] [{acc_id}] Onboarding check complete.")
    await context.close()
    await pw.stop()

async def main():
    print("[*] Hoàn tất onboarding tài khoản 1 (magjh64ylv)...")
    await finish_onboarding("acc_d5b0c7e2")
    print("[*] Hoàn tất onboarding tài khoản 2 (ywddiv6cxm)...")
    await finish_onboarding("acc_63746e8e")

if __name__ == "__main__":
    asyncio.run(main())
