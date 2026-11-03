const { chromium } = require(process.env.PW);
(async () => { const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1316, height: 1000 }, deviceScaleFactor: 2 });
  p.on('pageerror', e => console.log('ERR', e.message));
  await p.goto('file://' + __dirname + '/panels.html'); await p.waitForTimeout(1500);
  for (let i = 1; i <= 6; i++) await p.locator('#p' + i).screenshot({ path: __dirname + `/cut-${i}.png` });
  await b.close(); })();
