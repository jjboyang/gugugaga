// JavaScript for Automation. Never send a key to the frontmost application.
function run(argv) {
    const [op, title, artist] = JSON.parse(argv[0])
    const apps = Application("System Events").applicationProcesses.whose({
        bundleIdentifier: "com.tencent.QQMusicMac"
    })()
    if (!apps.length) return "absent"
    if (apps.length !== 1 || !apps[0].windows.length) return "waiting"
    const win = apps[0].windows[0]
    function field(element, name) {
        try { return String(element[name]() || "").trim() } catch (_) { return "" }
    }
    function children(parent) {
        return parent.entireContents().slice(0, 1200)
    }
    function named(element, regex) {
        return ["name", "description", "title"].some(key => regex.test(field(element, key)))
    }
    function press(nodes, regex) {
        const buttons = nodes.filter(el => field(el, "role") === "AXButton" &&
            el.enabled() && named(el, regex))
        if (buttons.length !== 1) return "waiting"
        buttons[0].actions.byName("AXPress").perform()
        return "sent"
    }
    const nodes = children(win)
    if (op === "pause") return press(nodes, /^(暂停|暂停播放|Pause)$/i)
    if (op === "probe" || op === "search") {
        const edits = nodes.filter(el => field(el, "role") === "AXTextField" &&
            (field(el, "subrole") === "AXSearchField" || named(el, /搜索|搜歌|search/i)) &&
            field(el, "subrole") !== "AXSecureTextField" && el.enabled())
        if (edits.length !== 1) return "waiting"
        if (op === "probe") return "ready"
        edits[0].value = title + " " + artist
        const confirms = edits[0].actions.whose({name: "AXConfirm"})()
        if (confirms.length === 1) {
            confirms[0].perform()
            return "sent"
        }
        return press(nodes, /^(搜索|搜歌|Search)$/i)
    }
    if (op === "play") {
        const hits = nodes.filter(el => field(el, "role") === "AXRow").map(children)
            .filter(row => {
                const text = row.filter(el => field(el, "role") === "AXStaticText")
                    .map(el => field(el, "value"))
                return text.includes(title) && text.includes(artist)
            })
        if (hits.length === 1) return press(hits[0], /^(播放|播放歌曲|Play)$/i)
    }
    return "waiting"
}
