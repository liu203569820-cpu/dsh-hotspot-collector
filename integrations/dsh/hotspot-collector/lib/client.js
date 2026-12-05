window.__ModuleLoader__.load({
  id: "@weicheng/dsh-hotspot-collector",
  factory(require) {
    const {createElement: h} = require("react");
    const key = "weicheng-hotspot-collector";
    function panel() {
      const base = new URL(document.querySelector("base[href]")?.href ?? "/", location.href);
      if (base.origin !== location.origin) return h("p", null, "宿主地址异常");
      if (!base.pathname.endsWith("/")) base.pathname += "/";
      return h("iframe", {
        title: "热点采集器", src: new URL("api/hotspot-collector/", base).href,
        style: {display:"block",width:"100%",height:"100%",minHeight:"320px",border:0}
      });
    }
    return {inject:["slots"], apply(ctx) {
      const disposers = [];
      function mount() {
        if (disposers.length || !ctx.slots?.register) return;
        disposers.push(ctx.slots.register({name:"main",key}, panel));
        disposers.push(ctx.slots.register({name:"sidebar.panellist",id:key,order:8,label:()=>"热点采集器"},
          () => h("span", {"aria-hidden":true}, "热")));
      }
      if (ctx.slots?.inject) ctx.slots.inject("sidebar.panellist", mount);
      else mount();
      ctx.effect(() => () => { for (const dispose of disposers.splice(0)) dispose?.(); });
    }};
  }
});
