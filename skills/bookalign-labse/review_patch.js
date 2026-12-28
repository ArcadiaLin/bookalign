// Pure path and patch operations, embedded in the self-contained review page.
"use strict";

const encode = steps => steps.map(([a,b]) => a+":"+b).join(" ");

function parse(w, path) {
  if(typeof path !== "string" || path.length > Math.max(2000,6*(w.source.length+w.target.length))) throw Error("请输入有效的配对路径。");
  let l=0, r=0;
  const steps = path.trim().split(/\s+/).map(part => {
    if(!/^\d+:\d+$/.test(part)) throw Error("用数字和英文冒号表示一行，例如 1:0。");
    const [a,b] = part.split(":").map(Number);
    if(!a && !b) throw Error("一行至少需要一段原文或译文。");
    l+=a;
    r+=b;
    return [a,b];
  });
  if(l!==w.source.length || r!==w.target.length) {
    throw Error("当前覆盖 "+l+" 段原文、"+r+" 段译文，需要 "+w.source.length+" 段原文、"+w.target.length+" 段译文。");
  }
  return steps;
}

function makePatch(data, decisions) {
  const edits=[];
  for(const w of data.windows) {
    if(decisions.has(w.id)) edits.push({
      id:w.id,pairs:w.pairs,original:w.candidates[0],path:decisions.get(w.id)
    });
  }
  if(data.kind==="proofread") {
    return {version:1,alignment_sha256:data.alignment_sha256,kind:data.kind,selection:data.selection,edits};
  }
  return {version:1,alignment_sha256:data.alignment_sha256,stride:data.stride,candidates:data.candidates,
    ...(data.pair_range ? {pair_range:data.pair_range} : {}),edits};
}

function readPatch(data, incoming) {
  const byId = new Map(data.windows.map(w=>[w.id,w]));
  if(incoming.version!==1||incoming.alignment_sha256!==data.alignment_sha256||
     incoming.kind!==data.kind||JSON.stringify(incoming.selection)!==JSON.stringify(data.selection)||
     JSON.stringify(incoming.pair_range)!==JSON.stringify(data.pair_range)||
     incoming.stride!==data.stride||incoming.candidates!==data.candidates||!Array.isArray(incoming.edits)||
     !incoming.edits.length) throw Error();
  const changes=new Map();
  for(const edit of incoming.edits) {
    const w=byId.get(edit.id);
    if(!w||changes.has(w.id)||JSON.stringify(w.pairs)!==JSON.stringify(edit.pairs)||edit.original!==w.candidates[0]) throw Error();
    changes.set(w.id,encode(parse(w,edit.path)));
  }
  return changes;
}

if (typeof module !== "undefined") module.exports = {parse, encode, makePatch, readPatch};
