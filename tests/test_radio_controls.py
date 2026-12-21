"""Exercise the settings filter and home phone inbox without a device or network."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "karaoke" / "static"
APP = (STATIC / "app.js").read_text("utf-8")


def js(source):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    script = f"""import {{wordsOf}} from {json.dumps((STATIC / "web.js").as_uri())};
    {source}"""
    subprocess.run([node, "--input-type=module", "-e", script], check=True)


def test_settings_search_is_local_and_keeps_edits():
    helpers = APP[APP.index("function matchesVoice("):APP.index("async function viewSettings")]
    click = APP[APP.index('document.getElementById("topSearch").onclick'):APP.index(
        "// ---------- remote control: screens")]
    js(helpers + """
      import assert from "node:assert/strict";
      const search = {value:"", focus(){this.focused=true}}, header={}, none={};
      const document = {getElementById:id=>({topSearch:header,settingsFind:search,
        noSettings:none})[id]};
      const location = {hash:"#/settings?find=voice"};
      const field = {dataset:{field:"radio_news_times"}, value:"my edit"};
      const studio = {dataset:{settingsCard:"Radio Voice inbox پیام صوتی"}};
      const other = {dataset:{field:"music_volume"}};
      const group = (...items)=>({querySelectorAll:()=>items});
      const groups = [group(field,studio),group(other)];
      const form = {querySelectorAll:()=>groups,querySelector:()=>({})};
      settingsFilter(form, [{key:"radio_news_times",group:"Radio",label:"News times"},
        {key:"music_volume",group:"Playback",label:"Volume",help:"Use the new levels"}], search);
    """ + click + """
      header.onclick({preventDefault(){}});
      assert.equal(search.focused,true);
      assert.equal(location.hash,"#/settings?find=voice");
      for(const query of ["VOICE inbox","vonce inbox","voiec","voce","voiice","پیام صوتی"]){
        search.value=query;search.oninput();
        assert(!studio.hidden && groups[1].hidden && none.hidden, query);
      }
      search.value="radio times";search.oninput();
      assert(!field.hidden && studio.hidden && groups[1].hidden);
      search.value="news";search.oninput();
      assert(!field.hidden && other.hidden, "new must not match when news is available");
      search.value="news tiems";search.oninput();
      assert(!field.hidden && other.hidden);
      search.value="nothinghere";search.oninput();assert(none.hidden===false);
      search.value="";search.oninput();assert(none.hidden && !other.hidden);
      assert.equal(field.value,"my edit");
      let songSearch=false;
      location.hash="#/library";
      const history={pushState:(_,__,hash)=>{location.hash=hash}};
      const route=()=>{songSearch=true};
      header.onclick({preventDefault(){}});
      assert(songSearch && location.hash==="#/search");
    """)


def test_home_phone_only_loads_recordings_after_opening_the_inbox():
    code = APP[APP.index("async function phoneInbox"):APP.index("async function voiceInbox")]
    assert APP.count('if (!WEB && PHONE_APP) phoneInbox(') == 2
    js(code + """
      import assert from "node:assert/strict";
      let WEB=true, PHONE_APP=true, calls=0, opens=0, scheduled;
      const setTimeout=f=>{scheduled=f}, clearTimeout=()=>{};
      const api=async path=>{
        assert.equal(path,"/api/radio/inbox/mobile");calls++;
        return {enabled:true,paired:true,pending:2,poll:60};
      };
      const panel={open:false,classList:{toggle(){}}}, inbox={replaceChildren(){}};
      const summary={parentElement:panel};
      const box={isConnected:true};
      box.querySelector=q=>q==="details"?panel:q==="[data-review]"?inbox:
        box.innerHTML ? summary:null;
      function voiceInbox(view,count){assert.equal(view,inbox);opens++;count(1)}
      await phoneInbox(box);assert.equal(calls,0);
      WEB=false;PHONE_APP=false;await phoneInbox(box);assert.equal(calls,0);
      PHONE_APP=true;await phoneInbox(box);
      assert.equal(summary.textContent,"Voice messages (2)");assert.equal(opens,0);
      panel.open=true;panel.ontoggle();assert.equal(opens,1);
      assert.equal(summary.textContent,"Voice messages (1)");
      box.isConnected=false;await scheduled();assert.equal(calls,1);
    """)
