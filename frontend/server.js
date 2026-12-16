const express = require('express');
const path = require('path');
const app = express();
const upstream = process.env.API_URL || 'http://127.0.0.1:8001';
app.disable('x-powered-by');
app.use(express.json({limit:'128kb'}));
app.use('/api', async (req, res) => {
  try {
    const headers = {'Content-Type':'application/json'};
    if (req.headers.authorization) headers.Authorization = req.headers.authorization;
    const response = await fetch(upstream + '/api' + req.url, {
      method:req.method, headers, signal:AbortSignal.timeout(15000),
      ...(['GET','HEAD'].includes(req.method) ? {} : {body:JSON.stringify(req.body)})
    });
    res.status(response.status);
    for (const h of ['content-type','content-disposition']) if(response.headers.has(h))res.setHeader(h,response.headers.get(h));
    res.send(Buffer.from(await response.arrayBuffer()));
  } catch { res.status(502).json({detail:'Сервер недоступен. Проверьте запуск backend.'}); }
});
app.use((req,res,next)=>{res.setHeader('X-Content-Type-Options','nosniff');res.setHeader('Referrer-Policy','same-origin');next();});
const publicFiles=new Set(['index.html','app.js','style.css','manifest.webmanifest','sw.js','icon.svg']);
app.get('/',(req,res)=>res.sendFile(path.join(__dirname,'index.html')));
app.get('/:file',(req,res)=>publicFiles.has(req.params.file)?res.sendFile(path.join(__dirname,req.params.file)):res.sendStatus(404));
const port=Number(process.env.PORT||3001);
app.listen(port,process.env.HOST||'127.0.0.1',()=>console.log(`TaskFlow: http://localhost:${port}`));
