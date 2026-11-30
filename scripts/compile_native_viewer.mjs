// Compile the maintained pure frame contracts, without copying a renderer.
import ts from "../frontend/node_modules/typescript/lib/typescript.js";
import fs from "node:fs";
import path from "node:path";
const output=process.argv[2];
if(!output)throw new Error("An explicit build directory is required");
fs.mkdirSync(output,{recursive:true});
for(const name of ["xpra-contract","xpra-frames"]){
 const source=fs.readFileSync(new URL("../frontend/src/lib/"+name+".ts",import.meta.url),"utf8");
 const result=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022,isolatedModules:true},reportDiagnostics:true});
 if(result.diagnostics?.some(d=>d.category===ts.DiagnosticCategory.Error))throw new Error("Native frame compilation refused");
 const code=result.outputText.replace('"./xpra-contract.ts"','"./xpra-contract.js"');
 fs.writeFileSync(path.join(output,name+".js"),code,"utf8");
}
process.stdout.write(JSON.stringify({compiler:"typescript",version:ts.version})+"\n");
