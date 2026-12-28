-- Mesa World - A simple mesa world with a player and ground

local RunService = game:GetService("RunService")
local Players = game:GetService("Players")
local AgentInputService = game:GetService("AgentInputService")

-- Workspace.Gravity = 196.2
Workspace.Gravity = 10

local BLOCK_SIZE = 0.75
local ENABLE_LARGE_RING = true -- 2026-11-06 カノン了承で戻す
local PICKUP_RANGE = 6
local PLACE_RANGE = 7
local PLACE_LIFT = 0.02 -- Place は指定の高さから少し浮かせて置く（接する面を「ふさがっている」と数えないため）
local HOLD_OFFSET = Vector3.new(0, 3.5, 0)
local THROW_SPAWN_OFFSET_Y = 2.5
local THROW_FORWARD_OFFSET = 1.75
local THROW_SPEED = 16
local THROW_UPWARD_SPEED = 6
local THROW_CARRY_VELOCITY_FACTOR = 0.35
local THROW_COLLISION_GRACE_PERIOD = 0.18
local MIN_THROW_SPEED = 0
local MAX_THROW_SPEED = 10
-- 庭に出る所: 家のポーチの段の前（飛び石の一つ目のあたり）。向きは初めのまま（-z ＝南）で、家に背を向けて庭を向く
-- （2026-11-07 カノン「家の前に立って家に背を向けてるべき」。それまでは庭の真ん中 (0, 3, 0)）
local PLAYER_SPAWN_POSITION = Vector3.new(2.3, 3, 7.0)
local OUT_OF_BOUNDS_Y = -200
local WORLD_BOUNDARY_HALF_EXTENT = 44
local WORLD_BOUNDARY_HEIGHT = 80
local WORLD_BOUNDARY_THICKNESS = 6
local GROUND_HEIGHT = 10
local GROUND_Y = -(GROUND_HEIGHT * 0.5)
local OCEAN_COLOR = Color3.fromRGB(52, 128, 168)
local OCEAN_SIZE = 600
local OCEAN_THICKNESS = 0.45
local OCEAN_TOP_Y = -0.5
local OCEAN_Y = OCEAN_TOP_Y - (OCEAN_THICKNESS * 0.5)
local ROCK_COLOR = Color3.fromRGB(176, 172, 166)
local ROCK_SPAWN_POSITION = Vector3.new(-12.5, 1.2, -19)
local ROCK_SIZE = Vector3.new(3.2, 2.1, 2.8)
local ROCK_IMPACT_ARM_DELAY = 1.0
local ROCK_IMPACT_COOLDOWN = 0.35
local ROCK_MIN_IMPACT_SPEED = 6
local ROCK_MIN_IMPACT_ENERGY = 3000
local ROCK_ENERGY_PER_CUBE = 3000
local ROCK_MAX_IMPACT_CUBES = 8

local heldBlocksByPlayer = {}
local placingBlocks = {} -- { block, startCFrame, targetCFrame, elapsed, duration }
local thrownBlocks = {} -- { block, elapsed, duration }
local trackedBlocks = {}
local impactBlockCounter = 0
local rockImpactStates = {}
-- 雪のおもちゃ（空と天気の節で中身を入れる）が、拾う・蹴る・置く・入力に足す決まり
local snowHooks = {}
-- 柚子の実（あとの節で中身を入れる）が、拾う・手が届くかに足す決まり
local fruitHooks = {}
-- 柚月が読む日本語の文（あとの節で中身を入れる）: noteInput（文に物の名前を入れるため）・sky（空の一行）
local textHooks = {}

-- 行動の結果。LastActionResult（符号）に加えて、柚月が読む日本語の一文を LastActionText に添える。
-- 文は resultText（「結果の日本語の文」の節で中身を入れる）が符号から作る。text を渡せばそれを使う
local resultSeq = {} -- player -> 結果を書いた回数（まとめて送る行動が、各手の終わりを見分けるため）
local resultText = nil
-- 道具の側の不具合（柚月の文で「ご主人様に伝えておきますね」と言った分など）を、カノンに届く所へ残す。
-- 柚月には、結果の一文のほかは何も見せない
-- （一番外側の local は Luau の上限いっぱいなので、textHooks の欄に置く）
textHooks.problem = function(what, detail)
    print("[garden-problem] " .. tostring(what) .. " " .. tostring(detail or ""))
end

local function setResult(player, code, text)
    resultSeq[player] = (resultSeq[player] or 0) + 1
    player:SetAttribute("LastActionResult", code)
    local t = text or (resultText and resultText(player, code)) or nil
    if t then
        player:SetAttribute("LastActionText", t)
        if string.find(t, "ご主人様に伝えておきますね", 1, true) then
            local hrp = player.Character and player.Character:FindFirstChild("HumanoidRootPart")
            local pos = hrp and string.format("(%.1f, %.1f, %.1f)", hrp.Position.X, hrp.Position.Y, hrp.Position.Z) or "体なし"
            local li = textHooks.lastInput and textHooks.lastInput(player) or ""
            textHooks.problem(code, "体 " .. pos .. " 行動 " .. li)
        end
    end
end

local function findWorkspaceChild(name)
    return Workspace:FindFirstChild(name)
end

local blockColors = {
    Sand = Color3.fromRGB(214, 186, 128),
    Slate = Color3.fromRGB(148, 136, 124),
    Yellow = Color3.fromRGB(232, 192, 74),
    Gold = Color3.fromRGB(232, 192, 74),
    Pink = Color3.fromRGB(255, 170, 190),
    Mint = Color3.fromRGB(150, 230, 200),
    Sky = Color3.fromRGB(150, 200, 255),
    Cream = Color3.fromRGB(255, 236, 170),
}

local blockPhysics = PhysicalProperties.new(
    0.7, -- density
    0.9, -- friction
    0.03, -- elasticity
    1.0, -- friction weight
    1.0 -- elasticity weight
)

local terrainPhysics = PhysicalProperties.new(
    2.0, -- density
    1.4, -- friction
    0.0, -- elasticity
    1.0, -- friction weight
    1.0 -- elasticity weight
)

--------------------------------------------------------------------------------
-- GROUND
--------------------------------------------------------------------------------

-- 庭: 見た目は renderer が RenderRole ごとに描く。ここでは当たり判定の箱と役割だけを置く。
local function placeStatic(name, size, pos, role, color, canCollide)
    local part = findWorkspaceChild(name) or Instance.new("Part")
    part.Name = name
    part.Size = size
    part.Position = pos
    part.Anchored = true
    part.CanCollide = canCollide ~= false
    part.Color = color or Color3.fromRGB(200, 200, 200)
    part.Material = Enum.Material.SmoothPlastic
    part.CustomPhysicalProperties = terrainPhysics
    part:SetAttribute("RenderRole", role)
    part.Parent = Workspace
    return part
end

-- 柵の外の野原と、柵の内側の芝生（上面 y=0）
placeStatic("Meadow", Vector3.new(240, 10, 240), Vector3.new(0, -5.05, 0), "Meadow", Color3.fromRGB(143, 209, 106))
placeStatic("Lawn", Vector3.new(40, 0.1, 34), Vector3.new(0, 0, -7), "Lawn", Color3.fromRGB(155, 227, 107))

-- 庭の後ろ（+Z）の家。1棟の切妻で、三角の面と扉が -Z（庭の側）を向く。
-- 寸法は、もとの家（壁 9.4×5.5×11.2・正面 z = 11）を HOUSE.K 倍した物（2026-12-25 柚月の新しい体に合わせて大きくした）。
-- 玄関の真ん中の x（2.35。扉はその少し東）と、玄関の段の下（z = 8.1）はもとのまま。大きくなった分は、奥と横へ広がる。renderer は壁の箱の高さ ÷ 5.5 を倍率として描く。
-- 当たり判定は見た目どおり: 壁の箱は軒の高さまで、その上に 44 度ほどの切妻の屋根（くさび2つ）、玄関は床と、段の代わりの坂
local HOUSE = { K = 1.7 }
HOUSE.x = 2.35 - 2.35 * HOUSE.K -- 家の真ん中
HOUSE.front = 8.1 + 2.9 * HOUSE.K -- 正面の壁
HOUSE.z = HOUSE.front + 5.6 * HOUSE.K
HOUSE.eave = 5.35 * HOUSE.K -- 家の真ん中から、軒先まで
HOUSE.gate = HOUSE.x + 4.7 * HOUSE.K + 3.8 -- 家の西の通り道の端（柵の始まり。壁から 3.8）
placeStatic("House", Vector3.new(9.4 * HOUSE.K, 5.5 * HOUSE.K, 11.2 * HOUSE.K), Vector3.new(HOUSE.x, 2.75 * HOUSE.K, HOUSE.z), "House", Color3.fromRGB(255, 243, 220))
do
    -- 屋根の面は renderer の瓦の上面（もとの寸法で、てっぺん 10.42、1 進むごとに 0.96 下がる）に合わせ、軒の張り出し 0.65 の先（高さ 5.28）まで
    local roofHalf, roofLow, roofTop, roofLen = HOUSE.eave, 5.28 * HOUSE.K, 10.42 * HOUSE.K, 12.76 * HOUSE.K
    for i, side in ipairs({ 1, -1 }) do
        -- くさびは -X の側が高い。+X 側の屋根はそのまま、-X 側は Y 軸まわりに半回転
        local at = Vector3.new(HOUSE.x + side * roofHalf / 2, (roofTop + roofLow) / 2, HOUSE.z)
        local roof = placeStatic("HouseRoof_" .. i, Vector3.new(roofHalf, roofTop - roofLow, roofLen), at, "Hidden", Color3.fromRGB(200, 80, 70))
        roof.Shape = Enum.PartType.Wedge
        roof.CFrame = CFrame.new(at) * CFrame.Angles(0, side == 1 and 0 or math.pi, 0)
    end
    -- 玄関の床と、そこへ上がる坂（絵では 3 段の石段）。道を引くときは物として避けない（HOUSE.floor）
    local top, w = 0.55 * HOUSE.K, 4.3 * HOUSE.K
    local z1, z2 = HOUSE.front - 1.75 * HOUSE.K, HOUSE.front - 2.9 * HOUSE.K
    placeStatic("HousePorch_Deck", Vector3.new(w, top, HOUSE.front - z1), Vector3.new(2.35, top / 2, (HOUSE.front + z1) / 2), "Hidden", Color3.fromRGB(205, 181, 150))
    local ramp = placeStatic("HousePorch_Ramp", Vector3.new(z1 - z2, top, w), Vector3.new(2.35, top / 2, (z1 + z2) / 2), "Hidden", Color3.fromRGB(205, 181, 150))
    ramp.Shape = Enum.PartType.Wedge
    ramp.CFrame = CFrame.new(2.35, top / 2, (z1 + z2) / 2) * CFrame.Angles(0, math.pi / 2, 0)
    HOUSE.floor = { HousePorch_Deck = true, HousePorch_Ramp = true }
    -- 床の両脇は、横から上がれない高さなので、道を引くときだけ見る細い壁を立てる（体には当たらない）
    HOUSE.sides = { { x0 = 2.35 - w / 2, x1 = 2.35 - w / 2 + 0.1 }, { x0 = 2.35 + w / 2 - 0.1, x1 = 2.35 + w / 2 } }
    HOUSE.sideZ = { z2 + 0.5, HOUSE.front }
    HOUSE.onPorch = function(x, z) return math.abs(x - 2.35) <= w / 2 and z >= z2 and z <= HOUSE.front end
end

-- ポーチの段から庭へ続く飛び石（ポーチは x = 2.35。段の下は z = 8.1）
local pathStones = {
    {2.2, 7.1}, {1.4, 5.3}, {0.7, 3.5}, {-0.1, 1.8},
}
for i, p in ipairs(pathStones) do
    placeStatic("PathStone_" .. i, Vector3.new(1.8, 0.12, 1.8), Vector3.new(p[1], 0.06, p[2]), "PathStone", Color3.fromRGB(232, 224, 208), false)
end

-- 看板「Crescent Grove」（当たり判定は柱だけ。板と腕は renderer が +X 側へ描く）
placeStatic("Sign", Vector3.new(0.4, 3.6, 0.4), Vector3.new(-5.6, 1.8, 8.2), "Sign", Color3.fromRGB(123, 90, 61))

-- 柵: x = ±20、z = -24 の三辺と、家の両脇（z = 10）
local function fenceLine(prefix, x1, z1, x2, z2)
    local dx, dz = x2 - x1, z2 - z1
    local length = math.sqrt(dx * dx + dz * dz)
    local count = math.floor(length / 4 + 0.5)
    for i = 0, count do
        local t = i / count
        placeStatic(prefix .. "_Post_" .. i, Vector3.new(0.5, 1.6, 0.5), Vector3.new(x1 + dx * t, 0.8, z1 + dz * t), "FencePost", Color3.fromRGB(217, 160, 102))
    end
    local cx, cz = (x1 + x2) / 2, (z1 + z2) / 2
    local size
    if math.abs(dx) > math.abs(dz) then
        size = Vector3.new(length, 0.22, 0.18)
    else
        size = Vector3.new(0.18, 0.22, length)
    end
    placeStatic(prefix .. "_RailHigh", size, Vector3.new(cx, 1.15, cz), "FenceRail", Color3.fromRGB(224, 173, 116))
    placeStatic(prefix .. "_RailLow", size, Vector3.new(cx, 0.6, cz), "FenceRail", Color3.fromRGB(224, 173, 116))
end
fenceLine("FenceWest", -20, -24, -20, 10)
fenceLine("FenceEast", 20, -24, 20, 10)
fenceLine("FenceSouth", -20, -24, 20, -24)
fenceLine("FenceBackWest", -20, 10, math.min(-8.5, HOUSE.x - 4.7 * HOUSE.K - 2.2), 10) -- 家の正面に重ならない所まで
fenceLine("FenceBackEast", HOUSE.gate, 10, 20, 10)

-- 木（当たり判定は幹だけ。葉は renderer が描く）
local trees = {
    {"Tree_1", -15, -18}, {"Tree_2", 15, -19}, {"Tree_3", -16, 4}, {"Tree_4", 14.5, 5},
    {"Tree_Out_1", -30, -10}, {"Tree_Out_2", 32, -16}, {"Tree_Out_3", -26, -36}, {"Tree_Out_4", 24, -38},
    {"Tree_Out_5", 0, -42}, {"Tree_Out_6", -38, 14}, {"Tree_Out_7", 36, 18},
}
-- 家のそばの木は柚子の木（実は「柚子の実と芽」の節が本体の物として付ける）
local yuzuTrees = { Tree_3 = true, Tree_4 = true, Tree_Out_6 = true, Tree_Out_7 = true }
for _, t in ipairs(trees) do
    local tree = placeStatic(t[1], Vector3.new(1, 4, 1), Vector3.new(t[2], 2, t[3]), "Tree", Color3.fromRGB(155, 107, 67))
    if yuzuTrees[t[1]] then
        tree:SetAttribute("Fruit", "yuzu")
    end
end

-- 茂み
local bushes = {
    {"Bush_1", -9.5, 8.6}, {"Bush_2", HOUSE.gate + 1, 8.6}, {"Bush_3", -18, -8}, {"Bush_4", 18, -10}, {"Bush_5", -6, -22},
}
for _, b in ipairs(bushes) do
    placeStatic(b[1], Vector3.new(2.2, 1.4, 2.2), Vector3.new(b[2], 0.7, b[3]), "Bush", Color3.fromRGB(108, 197, 81))
end

-- 花壇（木枠の箱。花は renderer が名前から決まった並びで描く）
placeStatic("FlowerBed_1", Vector3.new(7, 0.5, 2.2), Vector3.new(-9, 0.25, -4), "FlowerBed", Color3.fromRGB(176, 122, 79))
placeStatic("FlowerBed_2", Vector3.new(7, 0.5, 2.2), Vector3.new(9, 0.25, -4), "FlowerBed", Color3.fromRGB(176, 122, 79))
placeStatic("FlowerBed_3", Vector3.new(2.2, 0.5, 6), Vector3.new(-17, 0.25, -15), "FlowerBed", Color3.fromRGB(176, 122, 79))

-- 池（水面は通り抜ける）。属性 Pads は、睡蓮の葉の場所（池の真ん中から見た x,z の並び）。renderer はこの場所に葉を描き、
-- 庭に来るカエルはこの葉の上に乗る（「庭に来る動物」の節の「カエル」）。台本と絵で同じ場所になるように、ここで決めて渡す。
-- 数字は、2026-11-17 まで renderer が名前から決めていた並びと同じ（見た目は変えていない）
placeStatic("Pond", Vector3.new(9, 0.06, 6.5), Vector3.new(8, 0.03, -16), "Pond", Color3.fromRGB(124, 200, 240), false)
    :SetAttribute("Pads", "1.29,0.12;1.2,-1.81;-2.8,-0.49;-1.55,2.06")

-- ベンチ（座面の高さ 1.2 は、座った形のすねの長さに合わせてある。変えるなら player_sit.glb も作り直す）
placeStatic("Bench_1", Vector3.new(4.0, 1.2, 1.4), Vector3.new(-6, 0.6, -16), "Bench", Color3.fromRGB(200, 140, 90))

local invisibleWalls = {
    {
        name = "BoundaryNorth",
        size = Vector3.new(WORLD_BOUNDARY_HALF_EXTENT * 2, WORLD_BOUNDARY_HEIGHT, WORLD_BOUNDARY_THICKNESS),
        pos = Vector3.new(0, WORLD_BOUNDARY_HEIGHT / 2, WORLD_BOUNDARY_HALF_EXTENT + WORLD_BOUNDARY_THICKNESS / 2),
    },
    {
        name = "BoundarySouth",
        size = Vector3.new(WORLD_BOUNDARY_HALF_EXTENT * 2, WORLD_BOUNDARY_HEIGHT, WORLD_BOUNDARY_THICKNESS),
        pos = Vector3.new(0, WORLD_BOUNDARY_HEIGHT / 2, -WORLD_BOUNDARY_HALF_EXTENT - WORLD_BOUNDARY_THICKNESS / 2),
    },
    {
        name = "BoundaryEast",
        size = Vector3.new(WORLD_BOUNDARY_THICKNESS, WORLD_BOUNDARY_HEIGHT, WORLD_BOUNDARY_HALF_EXTENT * 2),
        pos = Vector3.new(WORLD_BOUNDARY_HALF_EXTENT + WORLD_BOUNDARY_THICKNESS / 2, WORLD_BOUNDARY_HEIGHT / 2, 0),
    },
    {
        name = "BoundaryWest",
        size = Vector3.new(WORLD_BOUNDARY_THICKNESS, WORLD_BOUNDARY_HEIGHT, WORLD_BOUNDARY_HALF_EXTENT * 2),
        pos = Vector3.new(-WORLD_BOUNDARY_HALF_EXTENT - WORLD_BOUNDARY_THICKNESS / 2, WORLD_BOUNDARY_HEIGHT / 2, 0),
    },
}

for _, wallDef in ipairs(invisibleWalls) do
    local wall = findWorkspaceChild(wallDef.name) or Instance.new("Part")
    wall.Name = wallDef.name
    wall.Size = wallDef.size
    wall.Position = wallDef.pos
    wall.Anchored = true
    wall.Transparency = 1
    wall.CanCollide = true
    wall.CanQuery = false
    wall.CanTouch = false
    wall.CustomPhysicalProperties = terrainPhysics
    wall.Parent = Workspace
end

--------------------------------------------------------------------------------
-- BLOCKS
--------------------------------------------------------------------------------

local function setPickupMetadata(block, colorName, renderRole)
    block:SetAttribute("RenderRole", renderRole or "PickupObject")
    block:SetAttribute("ItemColorName", colorName)
    block:SetAttribute("IsPickupObject", true)
    block:SetAttribute("IsCarryable", true)
    block:SetAttribute("CarryKind", renderRole or "Carryable")
end

local function createBlock(name, position, colorName)
    local existing = findWorkspaceChild(name)
    if existing then
        setPickupMetadata(existing, colorName, "PickupObject")
        trackedBlocks[existing] = true
        return existing
    end
    local block = Instance.new("Part")
    block.Name = name
    block.Size = Vector3.new(BLOCK_SIZE, BLOCK_SIZE, BLOCK_SIZE)
    block.Position = position
    block.Anchored = false
    block.Material = Enum.Material.Slate
    block.Color = blockColors[colorName]
    block.CustomPhysicalProperties = blockPhysics
    setPickupMetadata(block, colorName, "PickupObject")
    block.Parent = Workspace
    trackedBlocks[block] = true
    return block
end

local function createRock(name, position, size)
    local existing = findWorkspaceChild(name)
    if existing then
        setPickupMetadata(existing, "Slate", "Rock")
        existing.Color = ROCK_COLOR
        trackedBlocks[existing] = true
        return existing
    end

    local rock = Instance.new("Part")
    rock.Name = name
    rock.Size = size
    rock.Position = position
    rock.Anchored = false
    rock.Material = Enum.Material.Slate
    rock.Color = ROCK_COLOR
    rock.CustomPhysicalProperties = PhysicalProperties.new(
        8.0,
        0.9,
        0.0,
        1.0,
        1.0
    )
    setPickupMetadata(rock, "Slate", "Rock")
    rock.Parent = Workspace
    trackedBlocks[rock] = true
    return rock
end

local function createRing(name, position, colorName, rotationDegrees, size)
    local pitch = 0
    local yaw = 0
    local roll = 0
    if rotationDegrees then
        pitch = rotationDegrees[1] or pitch
        yaw = rotationDegrees[2] or yaw
        roll = rotationDegrees[3] or roll
    end
    local spawnCFrame = CFrame.new(position) * CFrame.Angles(math.rad(pitch), math.rad(yaw), math.rad(roll))

    local existing = findWorkspaceChild(name)
    if existing then
        setPickupMetadata(existing, colorName, "Ring")
        -- Snap ring to canonical spawn on script load so layout edits take effect without a db wipe.
        existing.Anchored = false
        existing.CFrame = spawnCFrame
        existing.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        existing.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
        trackedBlocks[existing] = true
        return existing
    end
    local ring = Instance.new("Part")
    ring.Name = name
    ring.Size = size
    ring.Shape = Enum.PartType.Ring
    ring.CFrame = spawnCFrame
    ring.Anchored = false
    ring.Material = Enum.Material.Plastic
    ring.Color = blockColors[colorName]
    ring.CustomPhysicalProperties = PhysicalProperties.new(
        0.45,
        0.35,
        0.18,
        1.0,
        1.0
    )
    setPickupMetadata(ring, colorName, "Ring")
    ring.Parent = Workspace
    trackedBlocks[ring] = true
    return ring
end

local baseBlockPile = {
    { pos = Vector3.new(4.0, 0.4, -8.0), color = "Pink" },
    { pos = Vector3.new(4.9, 0.4, -8.2), color = "Mint" },
    { pos = Vector3.new(5.8, 0.4, -7.9), color = "Sky" },
    { pos = Vector3.new(4.4, 0.4, -9.0), color = "Cream" },
    { pos = Vector3.new(5.3, 0.4, -9.1), color = "Pink" },
    { pos = Vector3.new(6.2, 0.4, -8.9), color = "Mint" },
    { pos = Vector3.new(4.8, 1.2, -8.5), color = "Sky" },
    { pos = Vector3.new(5.7, 1.2, -8.6), color = "Cream" },
}

for index, blockDef in ipairs(baseBlockPile) do
    createBlock("Block_" .. index, blockDef.pos, blockDef.color)
end
impactBlockCounter = #baseBlockPile

local rock = createRock("Rock_1", ROCK_SPAWN_POSITION, ROCK_SIZE)

-- 遊び用のボール（2026-11-06 カノン採用）。積み木より一回り大きく、よく転がりよく弾む。
-- 弾み具合は相手の物との平均になるので（芝生は 0）、ボール側を 1 より大きくして芝生の上で 0.65 にしている
local BALL_SIZE = 1.1
local BALL_COLOR = Color3.fromRGB(240, 112, 92)
local function createBall(name, position)
    local existing = findWorkspaceChild(name)
    if existing then
        trackedBlocks[existing] = true
        return existing
    end
    local ball = Instance.new("Part")
    ball.Name = name
    ball.Shape = Enum.PartType.Ball
    ball.Size = Vector3.new(BALL_SIZE, BALL_SIZE, BALL_SIZE)
    ball.Position = position
    ball.Anchored = false
    ball.Material = Enum.Material.Plastic
    ball.Color = BALL_COLOR
    ball.CustomPhysicalProperties = PhysicalProperties.new(0.3, 0.5, 1.3, 1.0, 1.0)
    setPickupMetadata(ball, "Coral", "Ball")
    ball.Parent = Workspace
    trackedBlocks[ball] = true
    return ball
end
createBall("Ball_1", Vector3.new(-3, 0.05 + BALL_SIZE / 2 + 0.01, -6))

-- エンジンの球には転がりの抵抗が無く、いつまでも転がって柵で跳ね返り続ける。
-- 転がっている間（縦にほとんど動いていない間）だけ、横の速さを少しずつ落として止める
local BALL_ROLL_DECEL = 2.5 -- 毎秒これだけ遅くなる（強さ5で蹴ると十数で止まる）
local function slowRollingBalls(dt)
    for _, part in ipairs(Workspace:GetChildren()) do
        local role = part:IsA("Part") and part:GetAttribute("RenderRole") or nil
        if (role == "Ball" or role == "Yuzu") and not part.Anchored and part.CanCollide then
            local v = part.AssemblyLinearVelocity
            local speed = math.sqrt(v.X * v.X + v.Z * v.Z)
            if speed > 0.01 and math.abs(v.Y) < 0.6 then
                local ratio = math.max(0, speed - BALL_ROLL_DECEL * dt) / speed
                part.AssemblyLinearVelocity = Vector3.new(v.X * ratio, v.Y, v.Z * ratio)
                part.AssemblyAngularVelocity = part.AssemblyAngularVelocity * ratio
            end
        end
    end
end
RunService.Heartbeat:Connect(slowRollingBalls)

if ENABLE_LARGE_RING then
    createRing("Ring_1", Vector3.new(40, 0.28, -42), "Yellow", { 0, 32, 0 }, Vector3.new(3.6, 0.56, 3.6))
end

--------------------------------------------------------------------------------
-- PLAYER
--------------------------------------------------------------------------------

local function getHumanoidRootPart(player)
    local character = player.Character
    if character then
        return character:FindFirstChild("HumanoidRootPart")
    end
    return nil
end

local function setPlayerBlockState(player, block)
    -- Intentionally keep pickup/held state implicit in observations.
    -- Agents can infer state from world changes and LastActionResult.
end

local function setupPlayer(player, shouldSpawnAtStart)
    local humanoid = nil
    local character = player.Character
    if character then
        humanoid = character:FindFirstChild("Humanoid")
    end

    if humanoid then
        humanoid.WalkSpeed = 16
        -- ジャンプを下げる試し（2026-11-05。実測: 足もと +1.82・乗れるのは 2.0 まで・2.25 は不可。元は 50 → +6.67・上限 +7.0）
        humanoid.JumpPower = 25.3
        -- humanoid.JumpPower = 5
    end

    if character then
        character:SetAttribute("ModelUrl", "asset://yuzuki.glb")

        local hrp = character:FindFirstChild("HumanoidRootPart")
        if hrp then
            hrp:SetAttribute("ModelYawOffsetDeg", 180)
            -- garden_lab: 撮影の見え方（レンダラーが読む）。生まれ直しても前の見え方を引き継ぐ
            hrp:SetAttribute("CameraView", player:GetAttribute("CameraView") or "eyes")
            if player:GetAttribute("CameraSide") then hrp:SetAttribute("CameraSide", player:GetAttribute("CameraSide")) end -- 自撮りを撮る側も
            if shouldSpawnAtStart ~= false then
                hrp.Position = PLAYER_SPAWN_POSITION
            end
        end
    end

    setResult(player, "Ready")
end

local function cleanupPlayer(player)
    local heldBlock = heldBlocksByPlayer[player]
    if heldBlock then
        heldBlocksByPlayer[player] = nil
        trackedBlocks[heldBlock] = nil
        rockImpactStates[heldBlock] = nil
        if heldBlock.Parent then
            heldBlock:Destroy()
        end
    end
end

local function resetPlayerToSpawn(player)
    local character = player.Character
    if not character then
        return
    end

    local hrp = character:FindFirstChild("HumanoidRootPart")
    local humanoid = character:FindFirstChild("Humanoid")
    if hrp then
        hrp.Position = PLAYER_SPAWN_POSITION
        hrp.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        hrp.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    end
    if humanoid then
        humanoid:CancelMoveTo()
    end
end

local function releaseBlockReferences(block)
    for player, heldBlock in pairs(heldBlocksByPlayer) do
        if heldBlock == block then
            heldBlocksByPlayer[player] = nil
            setPlayerBlockState(player, nil)
        end
    end

    local i = 1
    while i <= #placingBlocks do
        if placingBlocks[i].block == block then
            table.remove(placingBlocks, i)
        else
            i = i + 1
        end
    end

    local thrownIndex = 1
    while thrownIndex <= #thrownBlocks do
        if thrownBlocks[thrownIndex].block == block then
            table.remove(thrownBlocks, thrownIndex)
        else
            thrownIndex = thrownIndex + 1
        end
    end
end

local function destroyBlock(block)
    if not block.Parent then
        return
    end
    releaseBlockReferences(block)
    rockImpactStates[block] = nil
    trackedBlocks[block] = nil
    block:Destroy()
end

local function spawnImpactCubes(origin, count)
    for i = 1, count do
        impactBlockCounter = impactBlockCounter + 1
        local angle = (i / count) * math.pi * 2
        local radius = 1.1 + 0.35 * ((i - 1) % 3)
        local spawnOffset = Vector3.new(math.cos(angle) * radius, 0.9 + 0.15 * ((i - 1) % 2), math.sin(angle) * radius)
        local cube = createBlock("ImpactBlock_" .. impactBlockCounter, origin + spawnOffset, "Slate")
        cube.AssemblyLinearVelocity = Vector3.new(
            math.cos(angle) * (2.5 + i * 0.2),
            4.5 + i * 0.25,
            math.sin(angle) * (2.5 + i * 0.2)
        )
        cube.AssemblyAngularVelocity = Vector3.new(0, 6 + i, 0)
    end
end

local function armRockImpact(rockPart)
    rockImpactStates[rockPart] = {
        ignoreUntil = os.clock() + ROCK_IMPACT_ARM_DELAY,
        lastImpactAt = -math.huge,
    }

    rockPart.Touched:Connect(function(otherPart)
        if not otherPart or not otherPart:IsA("BasePart") or otherPart == rockPart then
            return
        end

        local state = rockImpactStates[rockPart]
        if not state then
            return
        end

        local now = os.clock()
        if now < state.ignoreUntil or now - state.lastImpactAt < ROCK_IMPACT_COOLDOWN then
            return
        end

        local speed = rockPart.AssemblyLinearVelocity.Magnitude
        if speed < ROCK_MIN_IMPACT_SPEED then
            return
        end

        local impactEnergy = 0.5 * rockPart:GetMass() * speed * speed
        if impactEnergy < ROCK_MIN_IMPACT_ENERGY then
            return
        end

        state.lastImpactAt = now
        local cubeCount = math.clamp(
            math.floor(impactEnergy / ROCK_ENERGY_PER_CUBE),
            1,
            ROCK_MAX_IMPACT_CUBES
        )
        spawnImpactCubes(rockPart.Position, cubeCount)
    end)
end

armRockImpact(rock)

--------------------------------------------------------------------------------
-- INPUT HANDLING
--------------------------------------------------------------------------------

local function getHumanoid(player)
    local character = player.Character
    if character then
        return character:FindFirstChild("Humanoid")
    end
    return nil
end

local function findNearestBlock(targetPosition, maxDistance)
    local closestBlock = nil
    local closestDistance = maxDistance

    for _, inst in ipairs(Workspace:GetDescendants()) do
        if inst:IsA("Part") and inst:GetAttribute("IsPickupObject") then
            local distance = (inst.Position - targetPosition).Magnitude
            if distance <= closestDistance then
                closestBlock = inst
                closestDistance = distance
            end
        end
    end

    return closestBlock
end

--------------------------------------------------------------------------------
-- 道を引く（物を避けて歩く）
--------------------------------------------------------------------------------
-- 体は歩いて物を押しのけない（world.toml の player_object_physics=false。2026-11-06 カノン採用）。
-- 物は壁のように体を止め、押し当てて止まると体がわずかに浮いて跳べなくなる。だから自動で歩くときは、
-- 当たり判定のある物の周りを 0.5 角の格子でふさいで A* で道を引き、物から少し離れた所を通る。
-- findPath(player, goal) は MoveTo のほか、あとで足す行動（名前で指す・拾う／置くで手の届く所まで歩く）からも呼べる。

local PATH_CELL = 0.5
local PATH_BODY_RADIUS = 1.0 -- 体が物に当たって止まる距離（実測 0.995〜1.005）
local PATH_HARD = PATH_BODY_RADIUS - 0.05 -- これより近い所は体が物にめり込む＝どうやっても通れない
local PATH_CLEARANCE = PATH_BODY_RADIUS + 0.35 -- 物からこれだけ離して通る（押し当てない余裕 0.35）
local PATH_CLEARANCE_TIGHT = PATH_BODY_RADIUS + 0.12 -- 道が無いときだけ、細い所（看板と家の角の間など）はこの余裕で通る
local PATH_GOAL_SNAP = 4.2 -- （物置の真ん中を指しても、そばまで行ける広さ）行き先がふさがっているとき、この範囲で一番近い空いた所へ行き先をずらす
local PATH_FLOOR_STEP = 0.3 -- 上の面が足もと＋これより低い物は床として扱う（芝生・乗っている木箱）
local PATH_HEAD = 4.5 -- 下の面が足もと＋これより高い物は頭の上を通る
local PATH_BOUND = WORLD_BOUNDARY_HALF_EXTENT
local PATH_ARRIVE = 0.6 -- 途中の点に着いたとみなす距離（体の MoveTo は 0.4 ほど手前で止まる）
local PATH_GOAL_ARRIVE = 0.5 -- 行き先に着いたとみなす距離
local PATH_GOAL_SETTLE = 1.0 -- 行き先のこの距離で止まって動かなくなったら、着いたことにする
local PATH_STUCK_TIME = 1.5 -- この秒数ほとんど近づけなければ、道を引き直す
local PATH_MAX_REPLANS = 3 -- 詰まったら、少し下がってから引き直す（この回数まで。2026-11-06 依頼）
local PATH_ENCLOSED_CELLS = 3000 -- 歩ける広さがこれより狭ければ「囲まれている」とみなす
local PATH_JUMP_DIRECT = 1.0 -- 跳んでからこの秒数の MoveTo は、跳ぶ先へまっすぐ向かう（木箱や屋根に乗るため）
local FEET_OFFSET = 2.55 -- HumanoidRootPart の中心から足もとまで

local PATH_W = math.floor(PATH_BOUND * 2 / PATH_CELL) + 1
local SQRT2 = math.sqrt(2)

local lastJumpAt = {} -- player -> os.clock()
local activePaths = {} -- player -> { points, index, goal, bestDist, lastProgressAt, replans }

local function cellOf(x, z)
    local i = math.floor((x + PATH_BOUND) / PATH_CELL + 0.5)
    local j = math.floor((z + PATH_BOUND) / PATH_CELL + 0.5)
    if i < 0 or j < 0 or i >= PATH_W or j >= PATH_W then
        return nil
    end
    return j * PATH_W + i
end

local function cellCenter(id)
    local i = id % PATH_W
    local j = (id - i) / PATH_W
    return i * PATH_CELL - PATH_BOUND, j * PATH_CELL - PATH_BOUND
end

-- いま体の高さで当たる物を集める（XZ の外接箱）
local function collectPathObstacles(player, feetY)
    local list = {}
    local held = heldBlocksByPlayer[player]
    -- 玄関の床や段の上から出るとき、玄関の外の物は、降りたあとの足もと（地面）の高さで見る（低い積み木を床と取り違えないため）
    local hrp = getHumanoidRootPart(player)
    local fromPorch = hrp and feetY < 7 and HOUSE.onPorch(hrp.Position.X, hrp.Position.Z)
    local floorY = feetY
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part.CanCollide and part ~= held and not HOUSE.floor[part.Name] then
            local cf = part.CFrame
            local s = part.Size
            local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
            local hx = (math.abs(r.X) * s.X + math.abs(u.X) * s.Y + math.abs(l.X) * s.Z) / 2
            local hy = (math.abs(r.Y) * s.X + math.abs(u.Y) * s.Y + math.abs(l.Y) * s.Z) / 2
            local hz = (math.abs(r.Z) * s.X + math.abs(u.Z) * s.Y + math.abs(l.Z) * s.Z) / 2
            local p = part.Position
            local feetY = (fromPorch and not HOUSE.onPorch(p.X, p.Z)) and math.min(floorY, 0.05) or floorY
            if p.Y + hy > feetY + PATH_FLOOR_STEP and p.Y - hy < feetY + PATH_HEAD then
                table.insert(list, { name = part.Name, x0 = p.X - hx, x1 = p.X + hx, z0 = p.Z - hz, z1 = p.Z + hz })
            end
        end
    end
    for _, s in ipairs(fromPorch and {} or HOUSE.sides) do -- 玄関の上からは、横へも降りられる（上がるのは段からだけ）
        table.insert(list, { name = "HousePorch_Deck", x0 = s.x0, x1 = s.x1, z0 = HOUSE.sideZ[1], z1 = HOUSE.sideZ[2] })
    end
    return list
end

-- 格子をふさぐ。hard = めり込む所、soft[id] = その格子をふさいでいる物の番号の並び
local function buildPathGrid(obstacles, clearance)
    local hard, soft = {}, {}
    for k, o in ipairs(obstacles) do
        local i0 = math.max(0, math.floor((o.x0 - clearance + PATH_BOUND) / PATH_CELL))
        local i1 = math.min(PATH_W - 1, math.ceil((o.x1 + clearance + PATH_BOUND) / PATH_CELL))
        local j0 = math.max(0, math.floor((o.z0 - clearance + PATH_BOUND) / PATH_CELL))
        local j1 = math.min(PATH_W - 1, math.ceil((o.z1 + clearance + PATH_BOUND) / PATH_CELL))
        for j = j0, j1 do
            local z = j * PATH_CELL - PATH_BOUND
            local dz = math.max(o.z0 - z, 0, z - o.z1)
            for i = i0, i1 do
                local x = i * PATH_CELL - PATH_BOUND
                local dx = math.max(o.x0 - x, 0, x - o.x1)
                local d = math.sqrt(dx * dx + dz * dz)
                if d < clearance then
                    local id = j * PATH_W + i
                    local list = soft[id]
                    if not list then
                        list = {}
                        soft[id] = list
                    end
                    table.insert(list, k)
                    if d < PATH_HARD then
                        hard[id] = true
                    end
                end
            end
        end
    end
    return hard, soft
end

-- 小さい順に取り出す二分ヒープ
local function heapPush(heap, id, f)
    local n = #heap + 1
    heap[n] = { id, f }
    while n > 1 do
        local parent = math.floor(n / 2)
        if heap[parent][2] <= heap[n][2] then break end
        heap[parent], heap[n] = heap[n], heap[parent]
        n = parent
    end
end

local function heapPop(heap)
    local top = heap[1]
    local last = table.remove(heap)
    if #heap > 0 then
        heap[1] = last
        local n = 1
        while true do
            local a, b = n * 2, n * 2 + 1
            local m = n
            if heap[a] and heap[a][2] < heap[m][2] then m = a end
            if heap[b] and heap[b][2] < heap[m][2] then m = b end
            if m == n then break end
            heap[m], heap[n] = heap[n], heap[m]
            n = m
        end
    end
    return top
end

local NEIGHBORS = {
    { 1, 0, 1 }, { -1, 0, 1 }, { 0, 1, 1 }, { 0, -1, 1 },
    { 1, 1, SQRT2 }, { 1, -1, SQRT2 }, { -1, 1, SQRT2 }, { -1, -1, SQRT2 },
}

-- 道が見つからなかったとき、どの物がふさいでいるかを名前で返す
local function blockerNames(obstacles, set)
    local names, seen = {}, {}
    for k in pairs(set) do
        local name = obstacles[k].name
        if not seen[name] then
            seen[name] = true
            table.insert(names, name)
        end
    end
    table.sort(names)
    return table.concat(names, ",")
end

-- 歩ける所を広げていき、その広さと、縁でふさいでいる物を返す（limit を超えたら打ち切り）
local function floodRegion(startId, passable, soft, limit)
    local seen = { [startId] = true }
    local queue = { startId }
    local head, count = 1, 0
    local frontier = {}
    while head <= #queue do
        local id = queue[head]
        head = head + 1
        count = count + 1
        if count > limit then
            return count, frontier
        end
        local i = id % PATH_W
        local j = (id - i) / PATH_W
        for _, nb in ipairs(NEIGHBORS) do
            if nb[3] == 1 then
                local ni, nj = i + nb[1], j + nb[2]
                if ni >= 0 and nj >= 0 and ni < PATH_W and nj < PATH_W then
                    local nid = nj * PATH_W + ni
                    if not seen[nid] then
                        seen[nid] = true
                        if passable(nid) then
                            table.insert(queue, nid)
                        elseif soft[nid] then
                            for _, k in ipairs(soft[nid]) do frontier[k] = true end
                        end
                    end
                end
            end
        end
    end
    return count, frontier
end

-- 道を引く。成功: { points = {Vector3...}, adjusted = 行き先をずらしたか }
-- 失敗: nil, "Blocked:名前,名前"（direct=true のときは道を引けない場所＝まっすぐ歩くしかない）
local function findPathWith(player, goal, clearance)
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        return nil, "NoBody"
    end
    local start = hrp.Position
    local feetY = start.Y - FEET_OFFSET
    local obstacles = collectPathObstacles(player, feetY)
    local hard, soft = buildPathGrid(obstacles, clearance)

    local startId = cellOf(start.X, start.Z)
    if not startId or hard[startId] then
        -- 屋根の上など、物の外接箱の中に立っているときは格子では道を引けない
        return { points = { goal }, adjusted = false, direct = true }
    end

    -- いま体が触れそうな物の近くは、そこから離れる向きに限って通ってよい（押し当てた所から抜け出すため）
    local escape = {}
    for _, k in ipairs(soft[startId] or {}) do escape[k] = true end
    local function passable(id)
        if hard[id] then return false end
        local list = soft[id]
        if not list then return true end
        for _, k in ipairs(list) do
            if not escape[k] then return false end
        end
        return true
    end
    local function strictFree(id)
        return not hard[id] and not soft[id]
    end

    -- 行き先がふさがっていれば、近くの空いた所へずらす
    local goalId = cellOf(goal.X, goal.Z)
    if not goalId then
        return nil, "OutOfBounds"
    end
    local adjusted = false
    local goalPoint = goal
    if not strictFree(goalId) then
        local best, bestD = nil, math.huge
        local reach = math.ceil(PATH_GOAL_SNAP / PATH_CELL)
        local gi = goalId % PATH_W
        local gj = (goalId - gi) / PATH_W
        for dj = -reach, reach do
            for di = -reach, reach do
                local ni, nj = gi + di, gj + dj
                if ni >= 0 and nj >= 0 and ni < PATH_W and nj < PATH_W then
                    local nid = nj * PATH_W + ni
                    if strictFree(nid) then
                        local cx, cz = cellCenter(nid)
                        local d = (cx - goal.X) ^ 2 + (cz - goal.Z) ^ 2
                        if d < bestD and d <= PATH_GOAL_SNAP * PATH_GOAL_SNAP then
                            best, bestD = nid, d
                        end
                    end
                end
            end
        end
        if not best then
            return nil, "Blocked:" .. blockerNames(obstacles, (function()
                local set = {}
                for _, k in ipairs(soft[goalId] or {}) do set[k] = true end
                return set
            end)())
        end
        goalId = best
        local cx, cz = cellCenter(best)
        goalPoint = Vector3.new(cx, goal.Y, cz)
        adjusted = true
    end

    -- A*（8方向。角をかすめる斜めは通らない）
    local gx, gz = cellCenter(goalId)
    local function h(id)
        local x, z = cellCenter(id)
        local dx, dz = math.abs(x - gx) / PATH_CELL, math.abs(z - gz) / PATH_CELL
        return math.max(dx, dz) + (SQRT2 - 1) * math.min(dx, dz)
    end
    local gScore = { [startId] = 0 }
    local cameFrom = {}
    local closed = {}
    local heap = {}
    heapPush(heap, startId, h(startId))
    local found = startId == goalId
    while #heap > 0 and not found do
        local node = heapPop(heap)
        local id = node[1]
        if not closed[id] then
            closed[id] = true
            if id == goalId then
                found = true
                break
            end
            local i = id % PATH_W
            local j = (id - i) / PATH_W
            for _, nb in ipairs(NEIGHBORS) do
                local ni, nj = i + nb[1], j + nb[2]
                if ni >= 0 and nj >= 0 and ni < PATH_W and nj < PATH_W then
                    local nid = nj * PATH_W + ni
                    if not closed[nid] and passable(nid) then
                        local ok = true
                        if nb[3] ~= 1 then
                            ok = passable(j * PATH_W + ni) and passable(nj * PATH_W + i)
                        end
                        if ok then
                            local g = gScore[id] + nb[3]
                            if gScore[nid] == nil or g < gScore[nid] then
                                gScore[nid] = g
                                cameFrom[nid] = id
                                heapPush(heap, nid, g + h(nid))
                            end
                        end
                    end
                end
            end
        end
    end

    if not found then
        -- 囲まれているのは体の側か行き先の側か。狭い方の縁でふさいでいる物を返す
        local startCount, startFrontier = floodRegion(startId, passable, soft, PATH_ENCLOSED_CELLS)
        if startCount <= PATH_ENCLOSED_CELLS then
            return nil, "Blocked:" .. blockerNames(obstacles, startFrontier)
        end
        local _, goalFrontier = floodRegion(goalId, passable, soft, PATH_ENCLOSED_CELLS)
        return nil, "Blocked:" .. blockerNames(obstacles, goalFrontier)
    end

    -- 格子の道を、見通せる所は飛ばしてまっすぐにする
    local cells = {}
    local id = goalId
    while id do
        table.insert(cells, 1, id)
        id = cameFrom[id]
    end
    local function clearLine(x0, z0, x1, z1)
        local dist = math.sqrt((x1 - x0) ^ 2 + (z1 - z0) ^ 2)
        local steps = math.max(1, math.ceil(dist / (PATH_CELL * 0.4)))
        for s = 1, steps do
            local t = s / steps
            local cid = cellOf(x0 + (x1 - x0) * t, z0 + (z1 - z0) * t)
            if not cid or not passable(cid) then
                return false
            end
        end
        return true
    end
    local points = {}
    local cx, cz = start.X, start.Z
    local k = 1
    while k < #cells do
        local far = k + 1
        for m = #cells, k + 1, -1 do
            local mx, mz = cellCenter(cells[m])
            if clearLine(cx, cz, mx, mz) then
                far = m
                break
            end
        end
        local fx, fz = cellCenter(cells[far])
        if far == #cells then
            break
        end
        table.insert(points, Vector3.new(fx, goal.Y, fz))
        cx, cz = fx, fz
        k = far
    end
    table.insert(points, goalPoint)
    return { points = points, adjusted = adjusted }
end

local function findPath(player, goal)
    local path, reason = findPathWith(player, goal, PATH_CLEARANCE)
    if path or string.sub(reason, 1, 8) ~= "Blocked:" then
        return path, reason
    end
    return findPathWith(player, goal, PATH_CLEARANCE_TIGHT)
end

local function cancelPath(player)
    activePaths[player] = nil
end

-- 体の MoveTo は行き先の 0.5 手前で「着いた」と止まるので、最後の点は進む向きに 0.45 先を指して、行き先ちょうどで止める
local MOVE_TO_STOP_SHORT = 0.45
local function issuePathMove(humanoid, state, fromPos)
    local target = state.points[state.index]
    if state.index < #state.points then
        humanoid:MoveTo(target)
        return
    end
    local prev = state.index > 1 and state.points[state.index - 1] or fromPos
    local dx, dz = target.X - prev.X, target.Z - prev.Z
    local len = math.sqrt(dx * dx + dz * dz)
    if len < 0.05 then
        humanoid:MoveTo(target)
        return
    end
    humanoid:MoveTo(target + Vector3.new(dx / len * MOVE_TO_STOP_SHORT, 0, dz / len * MOVE_TO_STOP_SHORT))
end

-- 道を引いて歩き始める。失敗したら動かずに理由を返す（LastActionResult は呼んだ側が決める）
local function walkAlongPath(player, humanoid, goal)
    local path, reason = findPath(player, goal)
    if not path then
        cancelPath(player)
        humanoid:CancelMoveTo()
        return false, reason
    end
    local state = {
        points = path.points,
        index = 1,
        goal = goal, -- 頼まれた行き先（ふさがっていてずらしたときも、こちらはそのまま）
        bestDist = math.huge,
        lastProgressAt = os.clock(),
        replans = 0,
    }
    activePaths[player] = state
    local hrp = getHumanoidRootPart(player)
    issuePathMove(humanoid, state, hrp and hrp.Position or path.points[1])
    return true, path
end

-- 詰まった所から離れる向き（まわりの物の外接箱の、いちばん近い点から遠ざかる向き。横へずれる分も少し足す）
local PATH_BACKOFF = 0.9
local PATH_BACKOFF_TIME = 0.7
local function backoffDirection(player, p, attempt)
    local feetY = p.Y - FEET_OFFSET
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { player.Character }
    local ax, az = 0, 0
    for _, hit in ipairs(Workspace:GetPartBoundsInRadius(p, PATH_BODY_RADIUS + 1.2, params)) do
        if hit:IsA("BasePart") and hit.CanCollide and hit.Name ~= "Lawn" and hit.Name ~= "Meadow" then
            local cf, sz = hit.CFrame, hit.Size
            local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
            local hx = (math.abs(r.X) * sz.X + math.abs(u.X) * sz.Y + math.abs(l.X) * sz.Z) / 2
            local hy = (math.abs(r.Y) * sz.X + math.abs(u.Y) * sz.Y + math.abs(l.Y) * sz.Z) / 2
            local hz = (math.abs(r.Z) * sz.X + math.abs(u.Z) * sz.Y + math.abs(l.Z) * sz.Z) / 2
            local c = hit.Position
            if c.Y + hy > feetY + PATH_FLOOR_STEP and c.Y - hy < feetY + PATH_HEAD then
                local nx = math.max(c.X - hx, math.min(c.X + hx, p.X))
                local nz = math.max(c.Z - hz, math.min(c.Z + hz, p.Z))
                local dx, dz = p.X - nx, p.Z - nz
                local d = math.sqrt(dx * dx + dz * dz)
                if d < 0.01 then
                    dx, dz, d = p.X - c.X, p.Z - c.Z, math.max(0.01, math.sqrt((p.X - c.X) ^ 2 + (p.Z - c.Z) ^ 2))
                end
                ax = ax + dx / d / (d + 0.2)
                az = az + dz / d / (d + 0.2)
            end
        end
    end
    local len = math.sqrt(ax * ax + az * az)
    if len < 0.001 then
        local hrp = getHumanoidRootPart(player)
        local f = hrp and hrp.CFrame.LookVector or Vector3.new(0, 0, 1)
        ax, az, len = -f.X, -f.Z, math.max(0.001, math.sqrt(f.X * f.X + f.Z * f.Z))
    end
    ax, az = ax / len, az / len
    -- 回ごとに左右へ少しずらす（左右対称に挟まれたときに、同じ所へ戻らないように）
    local side = (attempt % 2 == 1) and 0.6 or -0.6
    local sx, sz = ax - az * side, az + ax * side
    local sl = math.sqrt(sx * sx + sz * sz)
    return Vector3.new(sx / sl, 0, sz / sl)
end

-- 道の点を順にたどる。近づけなくなったら少し下がって引き直し、それでもだめなら止まって理由を残す
do
-- 着いたときの結果。頼まれた行き先から MOVE_SHORT より離れて止まったら、残りの距離を付けて返す
-- （行き先がふさがっていて近くの空いた所へずらしたとき・間の物で止まったときに「着きました」とだけ言わないため）
local MOVE_SHORT = 1.2
local function reachedCode(hrp, goal)
    if hrp and goal then
        local d = math.sqrt((goal.X - hrp.Position.X) ^ 2 + (goal.Z - hrp.Position.Z) ^ 2)
        if d > MOVE_SHORT then
            return "MoveToReached:Short:" .. string.format("%.1f", d)
        end
    end
    return "MoveToReached"
end
RunService.Heartbeat:Connect(function()
    local now = os.clock()
    for player, state in pairs(activePaths) do
        local hrp = getHumanoidRootPart(player)
        local humanoid = getHumanoid(player)
        if not hrp or not humanoid then
            activePaths[player] = nil
        elseif state.backoffUntil then
            -- 下がっている間。終わったら、同じ行き先へ道を引き直す（着いたら行う行動も引き継ぐ）
            if now >= state.backoffUntil then
                local ok, res = walkAlongPath(player, humanoid, state.goal)
                if ok then
                    activePaths[player].replans = state.replans
                    activePaths[player].onArrive = state.onArrive
                    activePaths[player].face = state.face
                else
                    setResult(player, "MoveFailed:" .. res)
                end
            end
        else
            local target = state.points[state.index]
            local p = hrp.Position
            local d = math.sqrt((target.X - p.X) ^ 2 + (target.Z - p.Z) ^ 2)
            local isLast = state.index == #state.points
            if d < (isLast and PATH_GOAL_ARRIVE or PATH_ARRIVE) then
                if isLast then
                    activePaths[player] = nil
                    local result = player:GetAttribute("LastActionResult")
                    if state.onArrive then
                        state.onArrive()
                    elseif type(result) == "string" and string.sub(result, 1, 13) == "MoveToStarted" then
                        if state.face and snowHooks.gazeAt then snowHooks.gazeAt(player, state.face) end
                        setResult(player, reachedCode(hrp, state.goal))
                    end
                else
                    state.index = state.index + 1
                    state.bestDist = math.huge
                    state.lastProgressAt = now
                    issuePathMove(humanoid, state, p)
                end
            elseif d < state.bestDist - 0.1 then
                state.bestDist = d
                state.lastProgressAt = now
            elseif now - state.lastProgressAt > PATH_STUCK_TIME then
                if isLast and d < PATH_GOAL_SETTLE then
                    activePaths[player] = nil
                    local result = player:GetAttribute("LastActionResult")
                    if state.onArrive then
                        state.onArrive()
                    elseif type(result) == "string" and string.sub(result, 1, 13) == "MoveToStarted" then
                        if state.face and snowHooks.gazeAt then snowHooks.gazeAt(player, state.face) end
                        setResult(player, reachedCode(hrp, state.goal))
                    end
                elseif state.replans < PATH_MAX_REPLANS then
                    state.replans = state.replans + 1
                    local away = backoffDirection(player, p, state.replans)
                    humanoid:MoveTo(p + away * PATH_BACKOFF)
                    state.backoffUntil = now + PATH_BACKOFF_TIME
                else
                    activePaths[player] = nil
                    humanoid:CancelMoveTo()
                    local feetY = p.Y - FEET_OFFSET
                    local obstacles = collectPathObstacles(player, feetY)
                    local _, soft = buildPathGrid(obstacles, PATH_CLEARANCE)
                    local set = {}
                    local id = cellOf(p.X, p.Z)
                    for _, k in ipairs((id and soft[id]) or {}) do set[k] = true end
                    setResult(player, "MoveFailed:Stuck:" .. blockerNames(obstacles, set))
                end
            end
        end
    end
end)
end

local function normalizeOrNil(vector)
    local magnitude = vector.Magnitude
    if magnitude <= 0.001 then
        return nil
    end
    return vector / magnitude
end

local function canReach(player, worldPosition, maxDistance)
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        return false
    end
    return (hrp.Position - worldPosition).Magnitude <= maxDistance
end

--------------------------------------------------------------------------------
-- 名前で指す・手の届く所まで歩いてから行う（2026-11-06 カノン承認）
--------------------------------------------------------------------------------
local atan2Yaw = math.atan2 or function(y, x) return math.atan(y, x) end

local function clampValue(v, lo, hi)
    return math.max(lo, math.min(hi, v))
end

-- 名前の物を探す
local function findNamed(name)
    if name == nil then return nil end
    local part = findWorkspaceChild(tostring(name))
    -- 置き場所が決まる前の庭園灯（地面の下で待っている）は、まだ庭に無い物として扱う（「庭園灯」の節）
    if part and part:GetAttribute("RenderRole") == "GardenLamp" and part:GetAttribute("Absent") == true then return nil end
    if part and part:IsA("BasePart") then
        return part
    end
    return nil
end

-- 家（House）は屋根の部品もまとめて一つの物として扱う
local HOUSE_PARTS = { "House", "HouseRoof_1", "HouseRoof_2" }
local function partsOfNamed(part)
    for _, n in ipairs(HOUSE_PARTS) do
        if part.Name == n then
            local list = {}
            for _, m in ipairs(HOUSE_PARTS) do
                local q = findWorkspaceChild(m)
                if q then table.insert(list, q) end
            end
            return list
        end
    end
    return { part }
end

-- 向きを考えた外接箱の半分の大きさ（世界の軸に沿った箱）
local function halfExtents(part)
    local cf, s = part.CFrame, part.Size
    local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
    return (math.abs(r.X) * s.X + math.abs(u.X) * s.Y + math.abs(l.X) * s.Z) / 2,
        (math.abs(r.Y) * s.X + math.abs(u.Y) * s.Y + math.abs(l.Y) * s.Z) / 2,
        (math.abs(r.Z) * s.X + math.abs(u.Z) * s.Y + math.abs(l.Z) * s.Z) / 2
end

-- 物（と、その仲間の部品）全体の外接箱
local function boundsOf(parts)
    local b = { minX = math.huge, maxX = -math.huge, minY = math.huge, maxY = -math.huge, minZ = math.huge, maxZ = -math.huge }
    for _, q in ipairs(parts) do
        local hx, hy, hz = halfExtents(q)
        local c = q.Position
        b.minX = math.min(b.minX, c.X - hx)
        b.maxX = math.max(b.maxX, c.X + hx)
        b.minY = math.min(b.minY, c.Y - hy)
        b.maxY = math.max(b.maxY, c.Y + hy)
        b.minZ = math.min(b.minZ, c.Z - hz)
        b.maxZ = math.max(b.maxZ, c.Z + hz)
    end
    return b
end

-- 体から見て一番近い物の縁の点（横の位置）と、そこから外へ向かう向き。体が物の上にいるときは中心から体の向きの縁
local function nearestEdge(b, p)
    local nx = clampValue(p.X, b.minX, b.maxX)
    local nz = clampValue(p.Z, b.minZ, b.maxZ)
    local dx, dz = p.X - nx, p.Z - nz
    local len = math.sqrt(dx * dx + dz * dz)
    if len >= 0.001 then
        return nx, nz, dx / len, dz / len, len
    end
    local cx, cz = (b.minX + b.maxX) / 2, (b.minZ + b.maxZ) / 2
    dx, dz = p.X - cx, p.Z - cz
    len = math.sqrt(dx * dx + dz * dz)
    if len < 0.001 then
        dx, dz, len = 0, -1, 1
    end
    dx, dz = dx / len, dz / len
    local tx = math.abs(dx) > 0.001 and ((dx > 0 and b.maxX - cx or cx - b.minX) / math.abs(dx)) or math.huge
    local tz = math.abs(dz) > 0.001 and ((dz > 0 and b.maxZ - cz or cz - b.minZ) / math.abs(dz)) or math.huge
    local t = math.min(tx, tz)
    return cx + dx * t, cz + dz * t, dx, dz, 0
end

-- 物のそばの、体を置ける所（物の縁から gap だけ離れた所）
local function approachGoalBounds(player, b, gap)
    local hrp = getHumanoidRootPart(player)
    local nx, nz, ox, oz = nearestEdge(b, hrp.Position)
    local d = PATH_BODY_RADIUS + gap
    return Vector3.new(nx + ox * d, hrp.Position.Y, nz + oz * d)
end

local function approachGoal(player, parts, gap)
    return approachGoalBounds(player, boundsOf(parts), gap)
end

-- 上から光線を下ろして、parts の上の面の高さを測る
local function surfaceY(parts, x, z, fromY)
    local params = RaycastParams.new()
    params.FilterType = Enum.RaycastFilterType.Include
    params.FilterDescendantsInstances = parts
    local hit = Workspace:Raycast(Vector3.new(x, fromY, z), Vector3.new(0, -(fromY + 20), 0), params)
    return hit and hit.Position.Y or nil
end

-- 物の向き（横の回転だけ）。積むときは下の物と向きをそろえて、まっすぐ立てる
local function yawOf(part)
    local l = part.CFrame.LookVector
    if math.abs(l.Y) > 0.9 then
        l = part.CFrame.RightVector
    end
    return atan2Yaw(-l.X, -l.Z)
end

-- 手の届く所まで歩いてから、同じ行動をもう一度呼ぶ（again）。道が無ければ MoveFailed を返す
local function walkThen(player, verb, goal, again)
    local humanoid = getHumanoid(player)
    if not humanoid then
        setResult(player, verb .. "Failed:NoBody")
        return
    end
    local ok, res = walkAlongPath(player, humanoid, goal)
    if not ok then
        setResult(player, "MoveFailed:" .. res)
        return
    end
    activePaths[player].onArrive = again
    setResult(player, verb .. "Walking")
end

local function releaseHeldBlock(player)
    local block = heldBlocksByPlayer[player]
    if not block then
        return nil
    end

    heldBlocksByPlayer[player] = nil
    setPlayerBlockState(player, nil)
    return block
end

local function parsePosition(pos)
    if type(pos) ~= "table" then return nil end
    local x = tonumber(pos[1])
    local y = tonumber(pos[2])
    local z = tonumber(pos[3])
    if not x or not y or not z then return nil end
    if x ~= x or y ~= y or z ~= z then return nil end
    return Vector3.new(x, y, z)
end

-- 手に持つ（拾う物が決まってから）
local function takeBlock(player, block)
    heldBlocksByPlayer[player] = block
    block.Anchored = false
    block.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
    block.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    block.CanCollide = false
    setPlayerBlockState(player, block)

    local impactState = rockImpactStates[block]
    if impactState then
        impactState.ignoreUntil = os.clock() + 0.25
    end

    if snowHooks.afterPickup then
        snowHooks.afterPickup(player, block)
    end
    if fruitHooks.afterPickup then
        fruitHooks.afterPickup(player, block)
    end
    if snowHooks.nest then
        snowHooks.nest.afterPickup(block) -- 木に掛けていた巣箱は、外れる
    end
    local dissolved = snowHooks.lastDissolved
    snowHooks.lastDissolved = nil
    if dissolved and dissolved.part == block then
        setResult(player, "PickupSuccess:Snowman:" .. dissolved.role .. ":" .. dissolved.other)
        return
    end
    setResult(player, "PickupSuccess")
end

-- 拾う。name（名前）か position（その近くの物）で指す。手が届かなければ、届く所まで歩いてから拾う
local function pickupBlock(player, inputData, walked)
    if heldBlocksByPlayer[player] then
        setResult(player, "PickupFailed:AlreadyHolding")
        return
    end

    if type(inputData) ~= "table" or (inputData.name == nil and inputData.position == nil) then
        setResult(player, "PickupFailed:MissingTarget")
        return
    end

    local block
    if inputData.name ~= nil then
        block = findNamed(inputData.name)
        if not block then
            setResult(player, "PickupFailed:NoSuchName:" .. tostring(inputData.name))
            return
        end
        if not block:GetAttribute("IsPickupObject") then
            setResult(player, "PickupFailed:NotCarryable:" .. block.Name)
            return
        end
    else
        local targetPosition = parsePosition(inputData.position)
        if not targetPosition then
            setResult(player, "PickupFailed:InvalidPosition")
            return
        end
        block = findNearestBlock(targetPosition, 1.5)
        if not block then
            setResult(player, "PickupFailed:NoBlock")
            return
        end
    end
    local why = snowHooks.pickupCheck and snowHooks.pickupCheck(player, block)
    if not why and snowHooks.nest then
        why = snowHooks.nest.pickupCheck(block) -- 小鳥が使っている巣箱は、掛けたままにする
    end
    if why then
        setResult(player, "PickupFailed:" .. why)
        return
    end

    -- 木に付いている実は、手が届く高さかどうかを実の決まりで見る（跳べば届くなら跳んでから取る）
    if fruitHooks.reach then
        local how, detail = fruitHooks.reach(player, block, walked)
        if how == "fail" then
            setResult(player, "PickupFailed:" .. detail)
            return
        elseif how == "walk" then
            walkThen(player, "Pickup", detail, function() pickupBlock(player, inputData, true) end)
            return
        elseif how == "jump" then
            fruitHooks.jumpAndTake(player, block, takeBlock)
            return
        elseif how == "take" then
            takeBlock(player, block)
            return
        end
    end

    if not canReach(player, block.Position, PICKUP_RANGE) then
        if walked then
            setResult(player, "PickupFailed:OutOfRange")
            return
        end
        walkThen(player, "Pickup", approachGoal(player, { block }, 0.5), function()
            pickupBlock(player, inputData, true)
        end)
        return
    end

    -- 落ち葉の山からは、ひとかかえ分けて持つ（「落ち葉の山」の節。ひとかかえの山は、そのまま持つ）
    if fruitHooks.splitLeaves and fruitHooks.splitLeaves(player, block) then
        return
    end
    takeBlock(player, block)
end

local function parseRotationDegrees(rotation)
    if rotation == nil then
        return nil
    end
    if type(rotation) == "number" then
        if rotation ~= rotation then
            return nil
        end
        return 0, tonumber(rotation), 0
    end
    if type(rotation) ~= "table" then
        return nil
    end

    local pitch = tonumber(rotation.pitch or rotation.x or rotation[1] or 0)
    local yaw = tonumber(rotation.yaw or rotation.y or rotation[2] or 0)
    local roll = tonumber(rotation.roll or rotation.z or rotation[3] or 0)
    if not pitch or not yaw or not roll then
        return nil
    end
    if pitch ~= pitch or yaw ~= yaw or roll ~= roll then
        return nil
    end
    return pitch, yaw, roll
end

local function getCurrentRotationCFrame(object)
    local pitch, yaw, roll = object.CFrame:ToOrientation()
    return CFrame.fromOrientation(pitch, yaw, roll)
end

local function getTargetPlacementCFrame(object, targetPosition, rotation)
    local rotationCFrame = getCurrentRotationCFrame(object)
    if rotation ~= nil then
        local pitch, yaw, roll = parseRotationDegrees(rotation)
        if pitch == nil then
            return nil
        end
        rotationCFrame = CFrame.fromOrientation(math.rad(pitch), math.rad(yaw), math.rad(roll))
    end
    return CFrame.new(targetPosition) * rotationCFrame
end

local function positionOccupied(player, targetCFrame, object)
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { heldBlocksByPlayer[player] }

    local probe = Instance.new("Part")
    probe.Size = object.Size
    probe.CFrame = targetCFrame
    probe.Shape = object.Shape

    local hits = Workspace:GetPartsInPart(probe, params)
    probe:Destroy()

    for _, hit in ipairs(hits) do
        if hit:IsA("Part") then
            -- 自分の体と重なるときは "Body" と返す（置く側が一歩下がってから置き直す）
            local parent = hit.Parent
            if player.Character and parent == player.Character then
                return true, "Body"
            end
            return true, hit.Name
        end
    end

    return false
end

-- 置く先を決める。on（その物の上）/ beside（その物の隣。空いている側を選ぶ）/ position（その位置）。
-- on と beside は、下や隣の物と横の向きをそろえてまっすぐ置く（積んだ塔が傾かないように）。
-- 返り値: 置く位置, 向き（CFrame の回転。nil なら今の向きのまま）, 歩いて近づく先の外接箱 / 失敗の符号
local function placeTarget(player, block, inputData)
    if inputData.on ~= nil then
        local part = findNamed(inputData.on)
        if not part then
            return nil, "NoSuchName:" .. tostring(inputData.on)
        end
        if part == block then
            return nil, "SameObject"
        end
        -- 巣箱を木に掛ける（「巣箱」の節）。巣箱と木の組み合わせでなければ nil が返り、ふつうに上へ置く
        if snowHooks.nest then
            local hpos, hrot, hnear = snowHooks.nest.target(player, block, part)
            if hpos then return hpos, hrot, hnear end
            if hrot then return nil, hrot end
        end
        -- 落ち葉を落ち葉の山に重ねる（「落ち葉の山」の節）。重ねられない大きさなら、その理由を返す
        local full = fruitHooks.leavesTarget and fruitHooks.leavesTarget(block, part)
        if full then return nil, full end
        -- 庭園灯の上は、細い柱の先なので置けない
        if part:GetAttribute("RenderRole") == "GardenLamp" then return nil, "OnLamp:" .. part.Name end
        -- 種を畑に置く（「畑と種まき」の節）。株の無い場所の上に置く。種と畑の組み合わせでなければ nil が返り、ふつうに上へ置く
        if fruitHooks.fieldTarget then
            local fpos, frot, fnear = fruitHooks.fieldTarget(player, block, part)
            if fpos then return fpos, frot, fnear end
        end
        -- 種を餌台に置く（「餌台とひまわりの種」の節）。盆の真ん中に物があれば、盆の上の空いた所に置く。
        -- 種と餌台の組み合わせでなければ nil が返り、ふつうに上へ置く
        if snowHooks.feederTarget then
            local tpos, trot, tnear = snowHooks.feederTarget(player, block, part, inputData)
            if tpos then return tpos, trot, tnear end
            if trot then return nil, trot end
        end
        local parts = partsOfNamed(part)
        local b = boundsOf(parts)
        local c = part.Position
        local topY = surfaceY(parts, c.X, c.Z, b.maxY + 2) or b.maxY
        local rot = CFrame.Angles(0, yawOf(part), 0)
        return Vector3.new(c.X, topY + block.Size.Y / 2, c.Z), rot, b
    elseif inputData.beside ~= nil then
        local part = findNamed(inputData.beside)
        if not part then
            return nil, "NoSuchName:" .. tostring(inputData.beside)
        end
        if part == block then
            return nil, "SameObject"
        end
        local yaw = yawOf(part)
        local frame = CFrame.Angles(0, yaw, 0)
        local right, look = frame.RightVector, frame.LookVector
        local _, hy = halfExtents(part)
        local baseY = part.Position.Y - hy
        local hrp = getHumanoidRootPart(player)
        local cands = {}
        for _, side in ipairs({
            { right, part.Size.X / 2 + block.Size.X / 2 + 0.06 },
            { -right, part.Size.X / 2 + block.Size.X / 2 + 0.06 },
            { look, part.Size.Z / 2 + block.Size.Z / 2 + 0.06 },
            { -look, part.Size.Z / 2 + block.Size.Z / 2 + 0.06 },
        }) do
            local q = part.Position + side[1] * side[2]
            -- 置く所の床の高さ（隣の物の下の面が芝生に少し埋まっていても、芝生の上に置く）
            local params = RaycastParams.new()
            params.FilterType = Enum.RaycastFilterType.Exclude
            params.FilterDescendantsInstances = { block, part, player.Character }
            local floor = Workspace:Raycast(Vector3.new(q.X, baseY + 0.5, q.Z), Vector3.new(0, -3, 0), params)
            local floorY = floor and math.max(baseY, floor.Position.Y) or baseY
            q = Vector3.new(q.X, floorY + block.Size.Y / 2, q.Z)
            local d = hrp and (q - hrp.Position).Magnitude or 0
            table.insert(cands, { pos = q, d = d })
        end
        table.sort(cands, function(x, y) return x.d < y.d end)
        local blockers = {}
        for _, cand in ipairs(cands) do
            local cf = CFrame.new(cand.pos + Vector3.new(0, PLACE_LIFT, 0)) * frame
            local occupied, by = positionOccupied(player, cf, block)
            if not occupied then
                return cand.pos, frame, boundsOf(partsOfNamed(part))
            end
            if by and by ~= part.Name then
                blockers[by] = true
            end
        end
        local names = {}
        for n in pairs(blockers) do table.insert(names, n) end
        table.sort(names)
        return nil, "NoRoomBeside" .. (#names > 0 and (":" .. table.concat(names, ",")) or "")
    end
    local targetPosition = parsePosition(inputData.position)
    if not targetPosition then
        return nil, "InvalidPosition"
    end
    local hs = block.Size / 2
    -- 指した高さが地面（芝生・野原）に少し埋まるときは、地面の上まで上げる（高さを細かく合わせなくて済むように）。
    -- 見るのは物の真ん中の高さ: 大きい物（岩など）を y=0 で指すと底は地面の 1 より深く埋まるので、底で見ると上げられなかった
    local params = RaycastParams.new()
    params.FilterType = Enum.RaycastFilterType.Include
    params.FilterDescendantsInstances = { findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow") }
    local ground = Workspace:Raycast(Vector3.new(targetPosition.X, targetPosition.Y + 1, targetPosition.Z), Vector3.new(0, -3, 0), params)
    if ground and targetPosition.Y - hs.Y < ground.Position.Y and targetPosition.Y > ground.Position.Y - 1 then
        targetPosition = Vector3.new(targetPosition.X, ground.Position.Y + hs.Y, targetPosition.Z)
    end
    return targetPosition, nil, {
        minX = targetPosition.X - hs.X, maxX = targetPosition.X + hs.X,
        minY = targetPosition.Y - hs.Y, maxY = targetPosition.Y + hs.Y,
        minZ = targetPosition.Z - hs.Z, maxZ = targetPosition.Z + hs.Z,
    }
end

-- 置く所のまわり（八方）で、体が立てて道も引ける所を探す。体に近い向きから順に試す
local function freeStandGoal(player, center, dist)
    local hrp = getHumanoidRootPart(player)
    if not hrp then return nil end
    local p = hrp.Position
    local base = atan2Yaw(p.Z - center.Z, p.X - center.X)
    local order = { 0, 1, -1, 2, -2, 3, -3, 4 }
    for _, k in ipairs(order) do
        local a = base + k * math.pi / 4
        local goal = Vector3.new(center.X + math.cos(a) * dist, p.Y, center.Z + math.sin(a) * dist)
        local path = findPath(player, goal)
        if path and not path.adjusted then
            return goal
        end
    end
    return nil
end

local function placeBlock(player, inputData, walked)
    local block = heldBlocksByPlayer[player]
    if not block then
        setResult(player, "PlaceFailed:EmptyHands")
        return
    end

    if type(inputData) ~= "table" or (inputData.position == nil and inputData.on == nil and inputData.beside == nil) then
        setResult(player, "PlaceFailed:MissingPosition")
        return
    end

    local targetPosition, rot, near = placeTarget(player, block, inputData)
    if not targetPosition then
        setResult(player, "PlaceFailed:" .. rot)
        return
    end
    if not canReach(player, targetPosition, PLACE_RANGE) then
        if walked then
            setResult(player, "PlaceFailed:OutOfRange")
            return
        end
        walkThen(player, "Place", approachGoalBounds(player, near, 0.6), function()
            placeBlock(player, inputData, true)
        end)
        return
    end

    -- 地面や下の物にぴったり接する高さだと、面の接触が「ふさがっている」と判定されて置けない。
    -- 置く側が高さを細かく合わせなくて済むよう、道具の側で少しだけ浮かせて置く（落ちる高さは気にならない程度）
    targetPosition = targetPosition + Vector3.new(0, PLACE_LIFT, 0)

    local targetCFrame
    if rot and inputData.rotation == nil then
        targetCFrame = CFrame.new(targetPosition) * rot
    else
        targetCFrame = getTargetPlacementCFrame(block, targetPosition, inputData.rotation)
    end
    if not targetCFrame then
        setResult(player, "PlaceFailed:InvalidRotation")
        return
    end

    local occupied, by = positionOccupied(player, targetCFrame, block)
    if occupied and by == "Body" and not walked then
        -- 置く所に自分の体が重なっている: そばの空いた所まで下がってから置き直す
        local dist = PATH_BODY_RADIUS + math.max(block.Size.X, block.Size.Z) / 2 + 0.5
        local goal = freeStandGoal(player, targetPosition, dist) or approachGoalBounds(player, near, dist - PATH_BODY_RADIUS)
        walkThen(player, "Place", goal, function()
            placeBlock(player, inputData, true)
        end)
        return
    end
    if occupied then
        setResult(player, "PlaceFailed:Occupied" .. (by and (":" .. by) or ""))
        return
    end

    local startCFrame = block.CFrame
    block.Anchored = true
    block.CanCollide = false
    releaseHeldBlock(player)

    table.insert(placingBlocks, {
        block = block,
        startCFrame = startCFrame,
        targetCFrame = targetCFrame,
        elapsed = 0,
        duration = 0.3,
        player = player,
    })

    -- 巣箱を木の幹に掛けた（「巣箱」の節）
    if snowHooks.nest and type(inputData.on) == "string" then
        local hung = snowHooks.nest.placed(block, findNamed(inputData.on))
        if hung then
            setResult(player, "PlaceSuccess:" .. hung)
            return
        end
    end
    -- 落ち葉を落ち葉の山の上に置いた（「落ち葉の山」の節）。置き終わりに、ひとつの山になる
    if fruitHooks.leavesPlaced then
        local merged = fruitHooks.leavesPlaced(block, type(inputData.on) == "string" and findNamed(inputData.on) or nil)
        if merged then
            setResult(player, "PlaceSuccess:" .. merged)
            return
        end
    end
    -- 種を畑の上に置いた（「畑と種まき」の節）。いつ芽を出すかを文に添える
    if fruitHooks.fieldPlaced and type(inputData.on) == "string" then
        local sownNote = fruitHooks.fieldPlaced(block, findNamed(inputData.on))
        if sownNote then
            setResult(player, "PlaceSuccess:" .. sownNote)
            return
        end
    end
    -- 雪玉を雪玉の上に置いても、大きさの釣り合いで雪だるまにならないと分かっているときは、その理由と次の手を文に添える
    if snowHooks.snowmanFit and type(inputData.on) == "string" then
        local fit = snowHooks.snowmanFit(block, findNamed(inputData.on))
        if fit then
            setResult(player, "PlaceSuccess:" .. fit)
            return
        end
    end
    -- ろうそくを氷の殻の上に置いたときなど、置いた時点で分かっていることを文に添える（「冬の庭」の節）
    if snowHooks.placeNote and type(inputData.on) == "string" then
        local note = snowHooks.placeNote(block, findNamed(inputData.on))
        if note then
            setResult(player, "PlaceSuccess:" .. note)
            return
        end
    end
    setResult(player, "PlaceSuccess")
end

local function clamp(value, minValue, maxValue)
    return math.max(minValue, math.min(maxValue, value))
end

local function getThrowDirection(inputData)
    if not inputData or not inputData.direction then
        return nil
    end

    local direction = parsePosition(inputData.direction)
    if not direction then
        return nil
    end
    return normalizeOrNil(direction)
end

local function getThrowSpeed(inputData)
    if not inputData or inputData.speed == nil then
        return clamp(THROW_SPEED, MIN_THROW_SPEED, MAX_THROW_SPEED)
    end

    return clamp(tonumber(inputData.speed) or THROW_SPEED, MIN_THROW_SPEED, MAX_THROW_SPEED)
end

local function round1(v)
    return math.floor(v * 10 + 0.5) / 10
end

-- Throw {at} の向きを決める。投げ方（体の前・上から出て、上向きの勢いが足される）と重力どおりに弧を数え、
-- 狙う点を通る一番低い弧の向きを返す（低い弧ほど勢いよく当たる）。届かなければ nil
local function solveThrowDirection(from, target, speed, forward)
    local g = Workspace.Gravity
    local hx, hz = target.X - from.X, target.Z - from.Z
    local hl = math.sqrt(hx * hx + hz * hz)
    if hl < 0.3 then
        return nil
    end
    hx, hz = hx / hl, hz / hl
    local prevErr, prevDir = nil, nil
    for step = -120, 160 do -- -60 度から 80 度まで 0.5 度きざみ
        local th = math.rad(step * 0.5)
        local c, sn = math.cos(th), math.sin(th)
        local d = Vector3.new(hx * c, sn, hz * c)
        local spawn = from + Vector3.new(0, THROW_SPAWN_OFFSET_Y, 0) + d * forward
        local dist = math.sqrt((target.X - spawn.X) ^ 2 + (target.Z - spawn.Z) ^ 2)
        local vh = speed * c
        if vh > 0.05 then
            local t = dist / vh
            local y = spawn.Y + (speed * sn + THROW_UPWARD_SPEED) * t - 0.5 * g * t * t
            local err = y - target.Y
            if err >= 0 then
                if prevErr == nil then
                    return d -- いちばん下向きでも上を通る（すぐ下の物を狙う）
                end
                -- 下を通っていた弧から上を通る弧へ変わった所の間を取る
                local f = -prevErr / (err - prevErr)
                return (prevDir * (1 - f) + d * f).Unit
            end
            prevErr, prevDir = err, d
        end
    end
    return nil
end

local function throwBlock(player, inputData)
    local hrp = getHumanoidRootPart(player)
    local block = heldBlocksByPlayer[player]
    if not hrp or not block then
        setResult(player, "ThrowFailed:EmptyHands")
        return
    end

    if not inputData or (not inputData.direction and inputData.at == nil) then
        setResult(player, "ThrowFailed:MissingDirection")
        return
    end

    local throwSpeed = getThrowSpeed(inputData)
    -- 大きい物（輪・木箱）は体に重ならない所から投げ出す（重なると体に弾かれて、狙いと違う方へ飛ぶ）
    local held = heldBlocksByPlayer[player]
    local forward = math.max(THROW_FORWARD_OFFSET, PATH_BODY_RADIUS + math.max(held.Size.X, held.Size.Z) / 2 + 0.15)
    local throwDirection
    if inputData.at ~= nil then
        -- 名前か [x, y, z] を狙う。届く弧（いちばん低い弧）の向きを道具が計算する
        local target
        if type(inputData.at) == "table" then
            target = parsePosition(inputData.at)
        else
            local part = findNamed(inputData.at)
            target = part and part.Position or nil
            if not part then
                setResult(player, "ThrowFailed:NoSuchName:" .. tostring(inputData.at))
                return
            end
        end
        if not target then
            setResult(player, "ThrowFailed:InvalidTarget")
            return
        end
        throwDirection = solveThrowDirection(hrp.Position, target, throwSpeed, forward)
        if not throwDirection then
            local dist = math.sqrt((target.X - hrp.Position.X) ^ 2 + (target.Z - hrp.Position.Z) ^ 2)
            setResult(player, "ThrowFailed:TooFar:" .. round1(dist))
            return
        end
        -- 投げる前に立ち止まって狙う方を向く
        cancelPath(player)
        local humanoid = getHumanoid(player)
        if humanoid then humanoid:CancelMoveTo() end
        hrp.AssemblyLinearVelocity = Vector3.new(0, hrp.AssemblyLinearVelocity.Y, 0)
        local pos = hrp.Position
        hrp.CFrame = CFrame.lookAt(pos, pos + Vector3.new(throwDirection.X, 0, throwDirection.Z))
    else
        throwDirection = getThrowDirection(inputData)
        if not throwDirection then
            setResult(player, "ThrowFailed:InvalidDirection")
            return
        end
    end

    local blockToThrow = releaseHeldBlock(player)
    if not blockToThrow then
        setResult(player, "ThrowFailed:EmptyHands")
        return
    end

    blockToThrow.Anchored = false
    blockToThrow.CanCollide = false
    blockToThrow.Position = hrp.Position
        + Vector3.new(0, THROW_SPAWN_OFFSET_Y, 0)
        + throwDirection * forward
    blockToThrow.AssemblyLinearVelocity = throwDirection * throwSpeed
        + Vector3.new(0, THROW_UPWARD_SPEED, 0)
        + hrp.AssemblyLinearVelocity * THROW_CARRY_VELOCITY_FACTOR
    blockToThrow.AssemblyAngularVelocity = Vector3.new(0, 8, 0)
    blockToThrow:SetNetworkOwner(nil)

    local impactState = rockImpactStates[blockToThrow]
    if impactState then
        impactState.ignoreUntil = os.clock() + THROW_COLLISION_GRACE_PERIOD
    end

    table.insert(thrownBlocks, {
        block = blockToThrow,
        elapsed = 0,
        duration = THROW_COLLISION_GRACE_PERIOD,
    })
    -- 当たったか・どこに落ちたかを、庭からの知らせ（NoticeText）で返す（末尾の見張り）
    snowHooks.flights = snowHooks.flights or {}
    snowHooks.flights[blockToThrow] = {
        player = player, t0 = os.clock(),
        target = type(inputData.at) == "string" and tostring(inputData.at) or nil,
        targetPos = type(inputData.at) == "table" and parsePosition(inputData.at) or nil,
    }

    setResult(player, "ThrowSuccess")
end

-- 名前を指して見る・撮るときに、目を向ける点と、その物の大きさ（2026-11-22）。
-- 木は当たり判定が幹だけなので、物の真ん中（幹の真ん中・高さ 2）を見ると、そばでは幹の根もとしか写らず、
-- 写真でも茂みの上が切れていた。実や花は茂みに付くので、木は茂みの真ん中を見て、大きさも茂みで測る。
-- 茂みの場所は renderer が描く木の形から（実の付く所 YUZU_SLOTS が、幹の上の端から 0.8〜3.3 上・幹から横へ 2.5 ほど）
snowHooks.aimOf = function(part)
    local role = part:GetAttribute("RenderRole")
    if role == "Tree" then
        return part.Position + Vector3.new(0, part.Size.Y / 2 + 2.0, 0), 6
    elseif role == "GardenLamp" then
        return part.Position + part.CFrame.RightVector * 0.6 + Vector3.new(0, part.Size.Y * 0.22, 0), part.Size.Y + 0.6 -- 腕の先のランタンまで入るように
    elseif role == "FieldPlant" and part:GetAttribute("Crop") == "pumpkin" and part:GetAttribute("CropStage") ~= "sprout" then
        return part.Position, 2.2 -- かぼちゃの株は、当たり判定の箱（幅 0.4）より広く葉を広げている（「畑と種まき」の節）
    elseif role == "YuzuSprout" then
        -- 芽から育って茂みの付いた木: 絵の側が描く茂みの球（真ん中の高さ CanopyY・半径 CanopyR）を見る。
        -- 根もとから茂みのてっぺんまでの真ん中を見ると、幹の長い木では茂みより下を向く（Codex 1 巡目）
        local cy, cr = tonumber(part:GetAttribute("CanopyY")), tonumber(part:GetAttribute("CanopyR"))
        if cy and cr and cr > 0 then
            return Vector3.new(part.Position.X, cy, part.Position.Z), cr * 2
        end
    end
    return part.Position, math.max(part.Size.X, part.Size.Y, part.Size.Z, 0.2)
end

-- 体を (dirX, dirZ) のほうへ向け、目線を target の高さへ傾ける（Look と、名前を指した MoveTo の着いたときが使う）
snowHooks.applyGaze = function(hrp, humanoid, dirX, dirZ, length, target, flatLook)
    if humanoid then
        humanoid:CancelMoveTo()
    end
    local pos = hrp.Position
    local ux, uz = dirX / length, dirZ / length
    if uz < 0 and math.abs(ux) < 0.002 then
        ux = 0.002 -- ちょうど南（回転なし）だと描画の側へ向きが送られず、目の絵が前の向きのまま撮れるため（StepOut と同じ）
    end
    hrp.CFrame = CFrame.lookAt(pos, pos + Vector3.new(ux, 0, uz))
    -- 目線の上下: 見た先の高さへ傾ける（目は体の中心から 2.0 上。絵の側が属性 LookPitch で目の絵を傾ける）。
    -- 足もとの近くの低い物を見たとき、水平のままだと画面の下にはみ出して写らないため。turn は水平に戻す。
    -- ほかの行動をすると水平に戻る（handleInput）
    local pitch = 0
    if target and not flatLook then
        -- 腰かけている間は、目も体が下がった分だけ低い
        local eyeUp = 2.0 - (((hrp:GetAttribute("Sitting") or "") ~= "" and snowHooks.sitDrop) or 0)
        pitch = math.deg(atan2Yaw(target.Y - (pos.Y + eyeUp), length))
        pitch = math.max(-60, math.min(45, pitch))
        if math.abs(pitch) < 3 then pitch = 0 end
    end
    hrp:SetAttribute("LookPitch", math.floor(pitch + 0.5))
end

-- その場で見る方向を変える。toward = 見たい地点 [x, y, z]、turn = 右回りの角度（180 で振り返る）
local function lookToward(player, inputData)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    if not hrp or type(inputData) ~= "table" then
        setResult(player, "LookFailed:NoData")
        return
    end

    local dirX, dirZ
    local target
    local flatLook = false
    if snowHooks.isMoonName(inputData.toward) then
        -- 月を見る。月は庭の物ではないので、その時の本物の向きへ体を向ける。
        -- 目線は、月が絵の真ん中より少し上に来るくらいに傾ける（月だけの空ではなく、月の下に庭や丘が入る絵になるように。
        -- 絵の上下は真ん中から 37 度ずつ。月が高いときは、傾けられる限りまで見上げる）
        local alt, az, up, seen, new = snowHooks.moonNow()
        if not up then
            setResult(player, "Looked:MoonDown") -- 沈んでいる: 向きは変えない（失敗にはしない。並びを止めない）
            return
        end
        if new then
            setResult(player, "Looked:MoonNew") -- 新月の前後: 太陽のそばで見えない。向きは変えない（太陽のほうを向かせない）
            return
        end
        local pitch = alt - 14
        if pitch < 3 then pitch = 0 end
        snowHooks.gazeMoon(hrp, humanoid, az, pitch)
        setResult(player, seen and "Looked:Moon" or "Looked:MoonClouded")
        return
    end
    if inputData.toward then
        if type(inputData.toward) == "table" then
            target = parsePosition(inputData.toward)
        else
            local part = findNamed(inputData.toward)
            target = part and snowHooks.aimOf(part) or nil -- 木は茂みを見る（snowHooks.aimOf）
            -- 芝生・野原は大きな板（真ん中が地面の下）なので、高さは見ずに向きだけ合わせる（目線は水平）
            if part and (part.Name == "Lawn" or part.Name == "Meadow") then
                flatLook = true
            end
        end
        if not target then
            setResult(player, "LookFailed:InvalidToward")
            return
        end
        dirX = target.X - hrp.Position.X
        dirZ = target.Z - hrp.Position.Z
    elseif inputData.turn ~= nil then
        local degrees = tonumber(inputData.turn)
        if not degrees then
            setResult(player, "LookFailed:InvalidTurn")
            return
        end
        local a = math.rad(degrees)
        local f = hrp.CFrame.LookVector
        dirX = f.X * math.cos(a) - f.Z * math.sin(a)
        dirZ = f.Z * math.cos(a) + f.X * math.sin(a)
    else
        setResult(player, "LookFailed:NeedTowardOrTurn")
        return
    end

    local length = math.sqrt(dirX * dirX + dirZ * dirZ)
    if length < 0.001 and flatLook then
        -- 芝生・野原の真ん中の真上に立っているときは、向きはそのままで目線だけ水平にする
        local f = hrp.CFrame.LookVector
        dirX, dirZ = f.X, f.Z
        length = math.sqrt(dirX * dirX + dirZ * dirZ)
    end
    if length < 0.001 then
        setResult(player, "LookFailed:SamePosition")
        return
    end
    snowHooks.applyGaze(hrp, humanoid, dirX, dirZ, length, target, flatLook)
    setResult(player, "Looked")
end

-- 名前を指した MoveTo で着いたとき: その物のほうを向いて、目線もその高さへ傾ける（2026-11-17）。
-- 柚月に届く映像は、家を出た瞬間の絵と、自分で見た瞬間の絵だけ。歩いて着いたままの向き（歩いてきた向き・水平）だと、
-- 足もとの小さな物や動物が絵の下に切れて、そばまで来たのに写らない（試しの庭で確かめた: 2.2 手前のリスが写らなかった）。
-- Look { toward = 名前 } と同じ向き・同じ傾き。次にほかの行動をすれば、目線は水平に戻る（handleInput）
snowHooks.gazeAt = function(player, part)
    local hrp = getHumanoidRootPart(player)
    if not hrp or not part or not part.Parent then return end
    if part.Name == "Lawn" or part.Name == "Meadow" then return end -- 大きな板: 向きも目線もそのまま
    local dirX, dirZ = part.Position.X - hrp.Position.X, part.Position.Z - hrp.Position.Z
    local length = math.sqrt(dirX * dirX + dirZ * dirZ)
    if length < 0.001 then return end
    snowHooks.applyGaze(hrp, getHumanoid(player), dirX, dirZ, length, (snowHooks.aimOf(part)), false)
end

-- 写真を撮る（2026-11-17 カノン「動物の写真を撮るというコマンドがあるといいのでは」）。
-- 柚月に届く映像は止まった絵だけなので、「その物に寄った一枚」を一手で撮れるようにする。歩かなくても、いまいる所から撮れる。
-- - いまいる所の目の位置から、名前を指した物へ体を向け、目線を合わせ、絵を寄せる（体の属性 PhotoZoom。絵の側が、その分だけ画角を狭める）。
-- - 絵を撮って残すのはサテライト（programs/garden の act）。撮ったら PhotoEnd を送って、寄せた絵を戻す。
--   送られなくても、次のほかの行動（handleInput）か、45 秒たてば戻る（寄せたままの景色の絵が続かないように）。
-- - 見え方は目の高さ（eyes）にする。庭の物は動かさない。動物の動きも変えない（動物でなくても、名前のある物は何でも撮れる）。
snowHooks.photoSeq = 0
snowHooks.photoAim = {} -- player -> いま撮っている物（撮り終えるまで、その物を追い続ける）
snowHooks.photoClear = function(player)
    local was = snowHooks.photoAim[player] ~= nil
    snowHooks.photoAim[player] = nil
    local hrp = getHumanoidRootPart(player)
    if hrp and (was or hrp:GetAttribute("PhotoZoom") ~= nil) then
        hrp:SetAttribute("PhotoZoom", nil)
        -- 写真のために傾けた目線も、水平に戻す（45 秒で戻るときは、ほかの行動が来ていないので、ここで戻さないと傾いたまま残る。
        -- Codex 1 巡目）。写真を撮っていないとき（Look で傾けた目線）には触らない
        hrp:SetAttribute("LookPitch", 0)
    end
end
-- 体を part へ向け、目線を合わせ、絵を寄せる。向きが決まらないとき（真上・真下）は false
snowHooks.photoAimAt = function(player, hrp, part)
    local pos = hrp.Position
    local target, size = snowHooks.aimOf(part) -- 木は茂みを撮る
    local dirX, dirZ = target.X - pos.X, target.Z - pos.Z
    local length = math.sqrt(dirX * dirX + dirZ * dirZ)
    if length < 0.3 then return false end
    snowHooks.applyGaze(hrp, getHumanoid(player), dirX, dirZ, length, target, false)
    -- 目線は、寄せた絵では 1 度のずれも大きいので、Look より細かく合わせる（Look は 3 度より小さい傾きを水平に丸める）
    local eyeUp = 2.0 - (((hrp:GetAttribute("Sitting") or "") ~= "" and snowHooks.sitDrop) or 0)
    local dy = target.Y - (pos.Y + eyeUp)
    local want = math.deg(atan2Yaw(dy, length))
    local pitch = math.max(-60, math.min(45, want))
    hrp:SetAttribute("LookPitch", math.floor(pitch * 10 + 0.5) / 10)
    -- どれだけ寄せるか: 物のいちばん長い辺が、絵の高さの 0.45 を占めるくらい。
    -- 0.652 は、寄せないときに、大きさ 1 の物が距離 1 で占める絵の高さの割合（1088×640 の絵で測った: 417 / 640）
    local dist = math.sqrt(length * length + dy * dy)
    local zoom = 0.45 / (0.652 * size / dist)
    -- 目線を傾けきれない分（真下に近い物）は、寄せすぎると絵から外れるので、その分だけ広く撮る
    local off = math.abs(want - pitch)
    if off > 0.5 then
        zoom = math.min(zoom, 0.46 / math.tan(math.rad(off)))
    end
    zoom = math.max(1, math.min(16, zoom))
    hrp:SetAttribute("PhotoZoom", math.floor(zoom * 100 + 0.5) / 100)
    return true
end
snowHooks.photo = function(player, inputData)
    -- 前の写真の寄せた絵が残っていれば、先に戻す（Codex 1 巡目: 写真のあとに続けた Photo が撮れずに返ると、前の倍率のまま景色が写っていた）
    snowHooks.photoClear(player)
    local hrp = getHumanoidRootPart(player)
    local name = nil
    if type(inputData) == "table" then
        -- まっさらな AI が書きそうな鍵も受け取る
        for _, k in ipairs({ "name", "of", "toward", "at", "target" }) do
            if type(inputData[k]) == "string" and inputData[k] ~= "" then
                name = inputData[k]
                break
            end
        end
    end
    if not hrp or not name then
        setResult(player, "PhotoFailed:NeedName")
        return
    end
    if snowHooks.isMoonName(name) then
        -- 月の写真。月を絵の真ん中に置いて寄せる。見えていないとき（沈んでいる・雲の向こう・新月の前後）は、月の無い空を「月の写真」として残さない
        local alt, az, up, seen, new = snowHooks.moonNow()
        if not seen then
            setResult(player, (not up and "PhotoFailed:MoonDown") or (new and "PhotoFailed:MoonNew") or "PhotoFailed:MoonClouded")
            return
        end
        cancelPath(player)
        player:SetAttribute("CameraView", "eyes")
        hrp:SetAttribute("CameraView", "eyes")
        snowHooks.gazeMoon(hrp, getHumanoid(player), az, alt)
        -- 寄せる倍率: 月の差し渡しが、絵の高さの 3 割ほどになる（絵の側の月の大きさ MOON_SIZE 58 のとき。寄せない絵では約 7%）。
        -- 目線を傾けきれない分（月がほぼ真上の土地）は、その分だけ広く撮る（photoAimAt と同じ決まり）
        local zoom = 4.4
        local off = alt - snowHooks.SKY_PITCH_MAX
        if off > 0.5 then
            zoom = math.max(1, math.min(zoom, 0.46 / math.tan(math.rad(off))))
        end
        hrp:SetAttribute("PhotoZoom", zoom)
        -- 月は 45 秒では絵の中をほとんど動かないので、追い続けない（photoAim には入れない。戻すのは photoClear）
        snowHooks.photoAim[player] = nil
        snowHooks.photoSeq = snowHooks.photoSeq + 1
        local seqMoon = snowHooks.photoSeq
        task.delay(45, function()
            if snowHooks.photoSeq == seqMoon then
                snowHooks.photoClear(player)
            end
        end)
        player:SetAttribute("PhotoName", "Moon")
        setResult(player, "Photographed")
        return
    end
    local part = findNamed(name)
    if not part then
        setResult(player, "PhotoFailed:NoSuchName:" .. name)
        return
    end
    local pos = hrp.Position
    local flat = math.sqrt((part.Position.X - pos.X) ^ 2 + (part.Position.Z - pos.Z) ^ 2)
    if flat < 0.3 or heldBlocksByPlayer[player] == part then
        -- 真上や真下の物: 向きが決まらない。手に持っている物: 頭の上にあって、目の絵には入らない
        -- （試しの庭で、持ったばかりの物を撮ると、元あった所の地面が写った）
        setResult(player, "PhotoFailed:SamePosition:" .. part.Name)
        return
    end
    -- ほぼ真上の物（頭の上の高い枝の実など）: 目線は上へ 45 度までしか傾かないので、絵に入らない（Codex 1 巡目）。
    -- 傾けきれない分が 30 度を超えるときは、撮らずに、少し離れてからと伝える
    local eyeUp0 = 2.0 - (((hrp:GetAttribute("Sitting") or "") ~= "" and snowHooks.sitDrop) or 0)
    local want0 = math.deg(atan2Yaw((snowHooks.aimOf(part)).Y - (pos.Y + eyeUp0), flat))
    if math.abs(want0 - math.max(-60, math.min(45, want0))) > 30 then
        setResult(player, "PhotoFailed:TooSteep:" .. part.Name)
        return
    end
    cancelPath(player)
    -- じっとしている動物は、こちらを向く（顔の写った一枚になるように。動物の節の snowHooks.animalFace）
    if snowHooks.animalFace and part:GetAttribute("RenderRole") == "Animal" then
        snowHooks.animalFace(part, pos.X, pos.Z)
    end
    player:SetAttribute("CameraView", "eyes")
    hrp:SetAttribute("CameraView", "eyes")
    snowHooks.photoAimAt(player, hrp, part)
    -- 撮り終える（PhotoEnd・次のほかの行動・45 秒）まで、その物を追い続ける（下の Heartbeat）。
    -- 絵が撮られるのは、この手が終わった少しあと。歩いている・飛んでいる動物は、その間に絵からずれる
    -- （試しの庭で、歩いているキツネが絵の端にずれ、飛んでいた小鳥は写らなかった）
    snowHooks.photoAim[player] = part
    snowHooks.photoSeq = snowHooks.photoSeq + 1
    local seq = snowHooks.photoSeq
    task.delay(45, function()
        if snowHooks.photoSeq == seq then
            snowHooks.photoClear(player)
        end
    end)
    -- 結果には、物の名前を入れない（名前に Failed・Started などの語が入っていると、並べた手の動かし方が、成功を失敗・途中と
    -- 取り違える。Codex 1 巡目）。名前は体の属性 PhotoName に書く（結果の文と、サテライトが読む）
    player:SetAttribute("PhotoName", part.Name)
    setResult(player, "Photographed")
end
-- 写真を撮っている間、撮る物を追う。物がいなくなったら（動物が帰ったなど）、最後に向いた所のままにする
RunService.Heartbeat:Connect(function()
    for player, part in pairs(snowHooks.photoAim) do
        local hrp = getHumanoidRootPart(player)
        if not hrp or not part.Parent then
            snowHooks.photoAim[player] = nil
        elseif heldBlocksByPlayer[player] ~= part then
            snowHooks.photoAimAt(player, hrp, part)
        end
    end
end)

-- garden_lab: 撮影の見え方を変える。eyes=自分の目／behind=少し後ろの上から／front=前から自分を見る
local CAMERA_VIEWS = { eyes = true, behind = true, front = true }
-- 「前から」の自撮りを、柚月から見てどちら側から撮るか（2026-12-25。体の向きを変えても、いつも右前からしか写らず、
-- 左の髪に着けた三日月を見られなかった）。選んだ側は、次に選ぶまで続く。選んでいなければ、描画が体に合わせて決める（柚月の体は左前）。
snowHooks.FRONT_SIDES = { left = "左前", right = "右前", center = "正面", left_side = "左横", right_side = "右横" }
snowHooks.frontSide = function(text)
    if type(text) ~= "string" then return nil end
    local w = string.lower((string.gsub(text, "[%s%-_]", "")))
    for _, tail in ipairs({ "から", "側" }) do
        if #w > #tail and string.sub(w, -#tail) == tail then w = string.sub(w, 1, #w - #tail) end
    end
    local words = { left = "left", frontleft = "left", leftfront = "left", ["左前"] = "left", ["左"] = "left", ["左斜め前"] = "left",
        right = "right", frontright = "right", rightfront = "right", ["右前"] = "right", ["右"] = "right", ["右斜め前"] = "right",
        center = "center", centre = "center", middle = "center", straight = "center", front = "center", ["正面"] = "center", ["真ん中"] = "center", ["真正面"] = "center",
        leftside = "left_side", sideleft = "left_side", ["左横"] = "left_side", ["左真横"] = "left_side",
        rightside = "right_side", sideright = "right_side", ["右横"] = "right_side", ["右真横"] = "right_side" }
    return words[w]
end
local function setCameraView(player, inputData)
    local hrp = getHumanoidRootPart(player)
    local d = type(inputData) == "table" and inputData or {}
    local mode, side = d.mode, nil
    for _, k in ipairs({ "side", "from", "angle" }) do
        if side == nil and type(d[k]) == "string" and d[k] ~= "" then side = d[k] end
    end
    -- mode に「front_left」「左前から」のように書かれた分と、side だけの分は、前からの自撮り
    if type(mode) == "string" and not CAMERA_VIEWS[mode] and snowHooks.frontSide(mode) then mode, side = "front", side or mode end
    if (mode == nil or mode == "") and side then mode = "front" end
    if not hrp or type(mode) ~= "string" or not CAMERA_VIEWS[mode] then
        setResult(player, "ViewFailed:UnknownMode")
        return
    end
    local key = nil
    if mode == "front" and side then
        key = snowHooks.frontSide(side)
        if not key then
            setResult(player, "ViewFailed:UnknownSide")
            return
        end
        player:SetAttribute("CameraSide", key)
        hrp:SetAttribute("CameraSide", key)
    end
    player:SetAttribute("CameraView", mode)
    hrp:SetAttribute("CameraView", mode)
    setResult(player, "View:" .. mode .. (key and (":" .. key) or ""))
end

-- 蹴る（2026-11-06 カノン採用）。歩いてうっかり動かすことが無くなった代わりに、わざと物を動かす手段。
-- 向きは体から物へ、少し上向き。速さは強さに比例し、重い物ほど遅くなる（重さの平方根に反比例）。
-- 木箱（重さ3375）は強く蹴ってもほとんど動かない。
local KICK_REACH = 1.2 -- 体の表面から物の表面までがこの距離以内なら足が届く
local KICK_MAX_HEIGHT = 1.5 -- 物の下の面が足もと＋これより高いと足が届かない
local KICK_DEFAULT_STRENGTH = 5
local KICK_SPEED_PER_STRENGTH = 1.6 -- 軽い物を強さ 1 で蹴ったときの速さ（強さ 10 で 16）
local KICK_REF_MASS = 1.0 -- これより重い物は √(基準 / 重さ) の割合で遅くなる
local KICK_UP_ANGLE = math.rad(20)

local function kickObject(player, inputData, walked)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    if not hrp then
        setResult(player, "KickFailed:NoBody")
        return
    end
    if type(inputData) ~= "table" or (inputData.name == nil and inputData.position == nil) then
        setResult(player, "KickFailed:MissingTarget")
        return
    end

    local target
    if inputData.name ~= nil then
        local found = findWorkspaceChild(tostring(inputData.name))
        if found and found:IsA("Part") and found:GetAttribute("IsPickupObject") then
            target = found
        end
    else
        local pos = parsePosition(inputData.position)
        if not pos then
            setResult(player, "KickFailed:InvalidPosition")
            return
        end
        target = findNearestBlock(pos, 1.5)
    end
    if not target then
        setResult(player, "KickFailed:NoTarget")
        return
    end
    if heldBlocksByPlayer[player] == target then
        setResult(player, "KickFailed:Holding")
        return
    end
    local why = (snowHooks.kickCheck and snowHooks.kickCheck(player, target))
        or (fruitHooks.kickCheck and fruitHooks.kickCheck(player, target))
        or (snowHooks.nest and snowHooks.nest.kickCheck(target))
    if why then
        setResult(player, "KickFailed:" .. why)
        return
    end
    if target.Anchored then
        -- 置いている途中（0.3 秒）の物
        setResult(player, "KickFailed:NotSettled")
        return
    end

    -- 足が届くか（体の表面から物の外接箱まで）
    local cf = target.CFrame
    local s = target.Size
    local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
    local hx = (math.abs(r.X) * s.X + math.abs(u.X) * s.Y + math.abs(l.X) * s.Z) / 2
    local hy = (math.abs(r.Y) * s.X + math.abs(u.Y) * s.Y + math.abs(l.Y) * s.Z) / 2
    local hz = (math.abs(r.Z) * s.X + math.abs(u.Z) * s.Y + math.abs(l.Z) * s.Z) / 2
    local p, t = hrp.Position, target.Position
    local dx = math.max(math.abs(t.X - p.X) - hx, 0)
    local dz = math.max(math.abs(t.Z - p.Z) - hz, 0)
    local gap = math.sqrt(dx * dx + dz * dz) - PATH_BODY_RADIUS
    local feetY = p.Y - FEET_OFFSET
    if t.Y - hy > feetY + KICK_MAX_HEIGHT then
        setResult(player, "KickFailed:TooHigh")
        return
    end
    -- 歩いて近づいたあとは、止まる位置のぶれ（道の行き先は 0.5〜1 手前で着いたことになる）を見込んで少し遠くまで届かせる
    local reach = walked and (KICK_REACH + 0.4) or KICK_REACH
    if gap > reach or t.Y + hy < feetY - 0.5 then
        if walked or t.Y + hy < feetY - 0.5 then
            setResult(player, "KickFailed:OutOfRange")
            return
        end
        walkThen(player, "Kick", approachGoal(player, { target }, KICK_REACH * 0.5), function()
            kickObject(player, inputData, true)
        end)
        return
    end

    local dirX, dirZ = t.X - p.X, t.Z - p.Z
    local len = math.sqrt(dirX * dirX + dirZ * dirZ)
    if len < 0.001 then
        local f = hrp.CFrame.LookVector
        dirX, dirZ, len = f.X, f.Z, math.sqrt(f.X * f.X + f.Z * f.Z)
    end
    dirX, dirZ = dirX / len, dirZ / len

    local strength = clamp(tonumber(inputData.strength) or KICK_DEFAULT_STRENGTH, 0, 10)
    local mass = target:GetMass()
    local speed = strength * KICK_SPEED_PER_STRENGTH * math.min(1, math.sqrt(KICK_REF_MASS / math.max(mass, 0.001)))

    -- 立ち止まって物の方を向いてから蹴る
    cancelPath(player)
    if humanoid then
        humanoid:CancelMoveTo()
    end
    hrp.CFrame = CFrame.lookAt(p, p + Vector3.new(dirX, 0, dirZ))

    local c, sn = math.cos(KICK_UP_ANGLE), math.sin(KICK_UP_ANGLE)
    target.AssemblyLinearVelocity = target.AssemblyLinearVelocity
        + Vector3.new(dirX * c * speed, sn * speed, dirZ * c * speed)

    setResult(player, "KickSuccess")
end

--------------------------------------------------------------------------------
-- 空と天気（時刻・天気・積雪をテキストの観察に出す。2026-11-06 カノン採用）
--------------------------------------------------------------------------------
-- 天気は garden_weather.py が weather.json と同じ値を庭の保存庫（store "garden" の "weather"）に書き、ここで読む。
-- 太陽と月は renderer の skyBodies と同じ式。計算した値は GardenSky（見えない目印の物）と体の属性に載せ、
-- renderer も GardenSky の天気で描く（テキストと絵がずれないように、天気の出どころを一つにする）。
local DataStoreService = game:GetService("DataStoreService")
local gardenStore = DataStoreService:GetDataStore("garden")

-- 庭の場所。既定は旭川。保存庫に "place"（start_garden.py が GARDEN_PLACE から書く。配布版など）があれば、
-- 下の保存庫の流れで差し替える（名前は旭川のときのまま。JST_OFFSET は場所の時差）
local SKY_LAT = 43.77
local SKY_LON = 142.37
local DEG = math.pi / 180
local JST_OFFSET = 9 * 3600
local WEATHER_STALE_SECONDS = 3 * 3600 -- renderer の WEATHER_STALE_MS と同じ。これより古い天気は使わない
local SNOW_HIDE_FROM = 0.5 -- renderer と同じ。積雪の白さがこれ以上（約 2.5cm）で花が雪に隠れる
local SKY_UPDATE_SECONDS = 10

local gardenWeather = nil -- 保存庫から読んだ天気（weather.json と同じ形）
local skyNow = nil -- 最後に計算した空（属性に載せた値）

local atan2 = math.atan2 or function(y, x) return math.atan(y, x) end

-- 黄道の経度・緯度（度）→ 旭川での高度・方位（度。方位は北0・東90）
local function eclipticToHorizontal(lonEcl, latEcl, d)
    local e = (23.439 - 0.00000036 * d) * DEG
    local l = lonEcl * DEG
    local b = latEcl * DEG
    local x = math.cos(b) * math.cos(l)
    local y = math.cos(e) * math.cos(b) * math.sin(l) - math.sin(e) * math.sin(b)
    local z = math.sin(e) * math.cos(b) * math.sin(l) + math.cos(e) * math.sin(b)
    local ra = atan2(y, x)
    local dec = math.asin(z)
    local ha = (280.46061837 + 360.98564736629 * d + SKY_LON) * DEG - ra
    local lat = SKY_LAT * DEG
    local alt = math.asin(math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(ha))
    local az = atan2(-math.cos(dec) * math.sin(ha), math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(ha))
    return alt / DEG, az / DEG
end

local function skyBodies(unixSeconds)
    local d = unixSeconds / 86400 - 10957.5
    local g = (357.528 + 0.9856003 * d) * DEG
    local sunLon = 280.46 + 0.9856474 * d + 1.915 * math.sin(g) + 0.02 * math.sin(2 * g)
    local mM = (134.963 + 13.064993 * d) * DEG
    local mF = (93.272 + 13.22935 * d) * DEG
    local moonLon = 218.316 + 13.176396 * d + 6.289 * math.sin(mM)
    local moonLat = 5.128 * math.sin(mF)
    local phase = (moonLon - sunLon) % 360
    local sunAlt, sunAz = eclipticToHorizontal(sunLon, 0, d)
    local moonAlt, moonAz = eclipticToHorizontal(moonLon, moonLat, d)
    return sunAlt, sunAz, moonAlt, moonAz, phase
end

-- 最後に分かっていた天気（古くても持ち続ける）。空の見た目・観察の値・雪玉を作れるかはこれで決める。
-- 天気の台本が止まっても、柚月には最後の空のまま見せる（道具の不調を柚月に見せないため）
local function lastWeather()
    if type(gardenWeather) ~= "table" then return nil end
    return gardenWeather
end

-- いまの天気として使えるか（3時間より古ければ使わない）。古い間は、雪玉が溶ける・転がして大きくなるを止める
local function knownWeather()
    local w = gardenWeather
    if type(w) ~= "table" then return nil end
    local at = tonumber(w.fetched_epoch)
    if not at or os.time() - at > WEATHER_STALE_SECONDS then return nil end
    return w
end

-- renderer の weatherLook の overcast（空の灰色っぽさ）と同じ
local function weatherOvercast(w)
    local key = (w and w.key) or "clear"
    local sub = tostring((w and w.sub) or "")
    if key == "clear" then
        return string.match(sub, "^([^_]*)") == "many" and 0.15 or 0
    elseif key == "cloudy" then
        return string.sub(sub, 1, 5) == "thick" and 0.85 or 0.6
    elseif key == "fog" then
        return 0.8
    elseif key == "rain" then
        return 0.9
    elseif key == "heavy_rain" or key == "thunder" then
        return 0.96
    elseif key == "snow" then
        return 0.85
    end
    return 0.6
end

-- いまの月（2026-11-23 カノン「月がないな？」）。月は絵にも空の一行にもあったが、どちらを向けば見えるかが柚月に届いていなかった。
-- 空の一行に向きと高さを書き、Look・Photo で "Moon" を指せるようにする。月は庭の物ではない（遠すぎて、庭の中の場所を持てない）ので、
-- 名前のある物にはせず、Look と Photo だけが、その時の本物の向きで受ける。
-- 新月の前後（太陽からの離れが MOON_NEW_DEG 度より小さい間）は、月は太陽のそばにあって見えない。絵の側も同じ数字で、月を描かない
-- （Codex 1 巡目: 晴れた昼の新月に、絵には何も無いのに「見えている」「月の写真を撮りました」と言っていた）
snowHooks.MOON_NEW_DEG = 12
snowHooks.moonIsNew = function(phase)
    local p = (tonumber(phase) or 180) % 360
    return p < snowHooks.MOON_NEW_DEG or p > 360 - snowHooks.MOON_NEW_DEG
end
-- 返すのは 高さ・方位（度。北 0・東 90）・出ているか・見えているか・新月で見えないのか。
-- 見えているの区切りは絵の側と同じ: 高さ 0.5 度より上・overcast 0.7 未満・新月の前後ではない
snowHooks.moonNow = function()
    local _, _, moonAlt, moonAz, phase = skyBodies(os.time())
    -- 確かめ用（DebugMoon）: 月の高さと方位（と満ち欠け）を決め打ちにする。Look・Photo の向きと文だけに効く（絵と空の一行は本物の月のまま）
    local force = snowHooks.moonForce
    if force then moonAlt, moonAz, phase = force.alt, force.az, force.phase or phase end
    local up = moonAlt > 0.5
    local new = snowHooks.moonIsNew(phase)
    return moonAlt, moonAz % 360, up, up and not new and weatherOvercast(lastWeather()) < 0.7, up and new
end
-- 月のある所の言い方（「東の空の高いところ」）。八方位は体の向き（FacingText）と同じ決まり。
-- 空の一行は 0.1 度に丸めた値で呼ぶので、ここでも同じ丸め方にそろえる（区切りのきわで、空の一行と Look の文が食い違わないように）
snowHooks.moonWhere = function(alt, az)
    alt = math.floor(alt * 10 + 0.5) / 10
    az = (math.floor(az * 10 + 0.5) / 10) % 360
    local names = { "北", "北東", "東", "南東", "南", "南西", "西", "北西" }
    local dir = names[math.floor(((az % 360) + 22.5) / 45) % 8 + 1]
    if alt < 15 then return dir .. "の空の低いところ" end
    if alt >= 50 then return dir .. "の空の高いところ" end
    return dir .. "の空"
end
-- 低い月を見た・撮ったときに足す一文。台本が見るのは高さと雲までで、その向きの丘や山並みに隠れているかは見ていない
-- （絵では、山並みを月の手前に描く。Codex 1 巡目）。絵に月が無かったときに、柚月が行き止まりにならないように書いておく
snowHooks.moonLowNote = function(alt)
    if alt < 15 then return "低い月は、丘や山並みの向こうに隠れていることがあります。" end
    return ""
end
-- 月を指す名前か（Look の toward・Photo の name）。まっさらな AI が書きそうな形も受け取る
snowHooks.isMoonName = function(name)
    if type(name) ~= "string" then return false end
    local n = string.lower((string.gsub(name, "^%s*(.-)%s*$", "%1")))
    return n == "moon" or n == "the moon" or n == "月" or n == "お月さま" or n == "お月様"
end
-- 目線を上へ傾けられる限り。庭の物は 45 度まで（applyGaze）。月は高く昇るので、月を見るときだけここまで傾ける
-- （絵の側 renderer も同じ数字で切っている）
snowHooks.SKY_PITCH_MAX = 80
-- 体を月のほうへ向ける。pitch は目線の上下（度）
snowHooks.gazeMoon = function(hrp, humanoid, az, pitch)
    local a = math.rad(az)
    -- 方位 → 庭の向き（北は z の大きい方・東は x の小さい方。絵の側の skyDirection と同じ）
    snowHooks.applyGaze(hrp, humanoid, -math.sin(a), math.cos(a), 1, nil, true)
    hrp:SetAttribute("LookPitch", math.floor(math.max(0, math.min(snowHooks.SKY_PITCH_MAX, pitch)) * 10 + 0.5) / 10)
end

local function snowCover(w)
    local depth = tonumber(w and w.snow_depth_cm) or 0
    if depth <= 0 then return 0, depth end
    return math.min(1, math.sqrt(depth / 10)), depth
end

local function moonPhaseName(phase)
    local names = { "new", "waxing_crescent", "first_quarter", "waxing_gibbous", "full", "waning_gibbous", "last_quarter", "waning_crescent" }
    return names[math.floor(((phase + 22.5) % 360) / 45) + 1]
end

local function round(v, n)
    local m = 10 ^ (n or 0)
    return math.floor(v * m + 0.5) / m
end

local skyMarker = findWorkspaceChild("GardenSky") or Instance.new("Part")
skyMarker.Name = "GardenSky"
skyMarker.Size = Vector3.new(0.2, 0.2, 0.2)
skyMarker.Position = Vector3.new(0, -30, 0)
skyMarker.Anchored = true
skyMarker.CanCollide = false
skyMarker.CanQuery = false
skyMarker.CanTouch = false
skyMarker.Transparency = 1
skyMarker:SetAttribute("RenderRole", "Hidden")
skyMarker.Parent = Workspace

--------------------------------------------------------------------------------
-- 花の季節（2026-11-13 カノン「雪解けたら即花壇に花が咲いてるの気持ち悪いな」）
--------------------------------------------------------------------------------
-- 秋・冬（9〜2月）に一度雪に埋もれたら（積雪 2.5cm 以上）、その冬は花が終わる。雪が解けても戻らず、花壇は土と枯れた茎だけになる。
-- 3月1日からは、雪の無い時間が重なるにつれて 芽（3日）→ つぼみ（10日）→ 花（20日）。3〜8月の雪は隠すだけ（育ちが止まるだけ）。
-- 一度も雪に埋もれなかった冬は、咲いたまま春を迎える（雪の降らない土地）。
-- 数え方: 起動したときの状態は、start_garden.py が天気の記録の全部（weather_history.jsonl。消さない）から数えて
-- 保存庫の "flowers" に書く。ここではその続きを、渡された天気の記録（weather_log）で数える
-- （一つの記録が効くのは次の記録まで、長くても 1 時間。記録の無い間は進めない）。庭を起動し直すたびに記録から数え直すので、
-- ここで数えた分を保存庫に残す必要は無い。
-- 起動し直したときに花の様子が変わらないよう、起動のときの数え方と、いつも同じ結果になるようにしてある:
-- - 月（季節）は、区間の始まりではなく、**その記録の時刻**で見る（数える区切りがどこに入っても、結果が変わらない）。
-- - **直近 1 時間 50 分ぶんは確定させず、毎回数え直す**（記録が遅れて届いても、その間なら取りこぼさない）。
--   確定した分（st）に、直近ぶんを仮に数え足したものが、今の様子（view）。"flowers" も、起動の 1 時間 50 分前までを数えた値が来る。
-- - **数え直しに要る記録が、いつも weather_log に入っているようにする。** weather_log は「雪玉を最後に溶かした時刻の
--   3 時間前（start_garden.py の LOG_MARGIN）」から後の記録。数え直しの始まりに効いている記録は、
--   さらに「一つの記録が効く長さ」だけ前にあり得る。だから 数え直す長さ（1 時間 50 分）＋ 効く長さ（1 時間）を、
--   3 時間より 10 分短くしてある（雪玉が溶けるのは 3 時間まで効かせているが、花は 1 時間。Codex 2 巡目: 3 時間のままだと、
--   天気の取得が 2 時間以上空いたときに、起動のときの数え方と最大 1 時間ずれた）。
--   10 分の余裕は、ここで数える時刻と、雪玉を溶かした時刻（同じ回の少しあとに取る）が数秒ずれるため（Codex 3 巡目）。
-- **決まりは start_garden.py の flower_state と同じ。数字や月を変えるときは両方を変える**（tests/test_garden.py が見比べる）。
-- "flowers" が届かない庭（記録を数えられなかったとき）は、今までどおり「雪が無ければ咲いている」のまま。
-- 絵は renderer が GardenSky の属性 FlowerStage（0 花が無い・1 芽・2 つぼみ・3 花）で描き分ける
do
    local FLOWER_COVER_CM = 2.5
    local FLOWER_SPROUT, FLOWER_BUD, FLOWER_BLOOM = 3 * 86400, 10 * 86400, 20 * 86400
    local FLOWER_REC_MAX = 1 * 3600
    local FLOWER_SETTLE = 2 * 3600 - 600
    local st = { loaded = false, ended = false, grow = FLOWER_BLOOM, year = nil, at = nil } -- 確定した分（at まで数えた）
    local view = st -- 今の様子（確定した分に、直近ぶんを仮に数え足したもの）
    local forced = nil -- 確かめ用（DebugFlowers）で決め打ちした { stage, ended }

    -- 時刻 t0 の記録（積雪 depth cm）が効いている区間のうち [a, b) を、状態 s に数える
    local function seg(s, t0, depth, a, b)
        local d = os.date("!*t", math.floor(t0) + JST_OFFSET)
        local m = d.month
        local year = m >= 3 and d.year or d.year - 1 -- 3月1日で切り替わる「花の年」
        local covered = depth >= FLOWER_COVER_CM
        local cold = m >= 9 or m <= 2
        if s.year == nil then
            s.year = year
            -- 記録の始まりで、春なのにもう雪に埋もれていた庭: 咲いたままにはせず、芽の前から始める
            if covered and m >= 3 and m <= 5 then s.grow = 0 end
        elseif year ~= s.year then
            s.year = year
            if s.ended then -- 冬に終わった花は、3月1日から育ち直す
                s.ended = false
                s.grow = 0
            end
        end
        if covered then
            if cold then s.ended = true end
        elseif not s.ended and not cold then
            s.grow = math.min(FLOWER_BLOOM, s.grow + (b - a))
        end
    end

    -- 天気の記録 items（時刻順）のうち、from から to までの分を状態 s に数える
    local function count(s, items, from, to)
        for i, rec in ipairs(items) do
            local t0 = tonumber(rec.t)
            if t0 then
                local nextT = items[i + 1] and tonumber(items[i + 1].t) or math.huge
                local a = math.max(from, t0)
                local b = math.min(to, nextT, t0 + FLOWER_REC_MAX)
                if a < b then seg(s, t0, tonumber(rec.snow_depth_cm) or 0, a, b) end
            end
        end
    end

    -- 確定した分 s（s.at まで数えてある）を now の FLOWER_SETTLE 前まで進め、そこから now までを仮に数え足した「今の様子」を返す
    local function advance(s, items, now)
        local settleTo = now - FLOWER_SETTLE
        if settleTo > s.at then
            count(s, items, s.at, settleTo)
            s.at = settleTo
        end
        local v = { ended = s.ended, grow = s.grow, year = s.year }
        count(v, items, s.at, now)
        return v
    end

    local function stageNow()
        if forced then return forced.stage end
        if view.ended then return 0 end
        if view.grow >= FLOWER_BLOOM then return 3 end
        if view.grow >= FLOWER_BUD then return 2 end
        if view.grow >= FLOWER_SPROUT then return 1 end
        return 0
    end
    snowHooks.flowerStage = stageNow

    -- 保存庫の "flowers" を読み（まだなら）、天気の記録で now まで数える。空と天気の流れから呼ぶ
    snowHooks.flowerTick = function(now)
        if not st.loaded then
            local ok, fl = pcall(function() return gardenStore:GetAsync("flowers") end)
            if ok and type(fl) == "table" and tonumber(fl.at) then
                st.ended = fl.ended == true
                st.grow = clampValue(tonumber(fl.grow) or FLOWER_BLOOM, 0, FLOWER_BLOOM)
                st.year = tonumber(fl.year)
                st.at = tonumber(fl.at)
                st.loaded = true
            end
        end
        local items = snowHooks.weatherLog
        if not st.loaded or not items then return end
        view = advance(st, items, now)
    end

    -- 花壇の説明（柚月が読む）。covered は、いま花が雪に隠れる積雪があるか
    snowHooks.flowerBedText = function(covered, part)
        local stage = stageNow()
        if covered then
            return stage == 3 and "花壇（木枠の箱）。花は雪の下に隠れている。" or "花壇（木枠の箱）。雪をかぶっている。"
        elseif stage == 3 then
            -- 咲いている花の種類（花壇の属性 FlowerKind。「木の一年」の節）。今までの花・属性の無い花壇は「花」
            local kind = part and fruitHooks.FLOWER_KIND_JA and fruitHooks.FLOWER_KIND_JA[part:GetAttribute("FlowerKind")] or "花"
            return "花壇（木枠の箱）。" .. kind .. "が咲いている。"
        elseif stage == 2 then
            return "花壇（木枠の箱）。つぼみが付いている。"
        elseif stage == 1 then
            return "花壇（木枠の箱）。土から、小さな芽が出ている。"
        end
        local ended = view.ended
        if forced then ended = forced.ended end
        if ended then
            return "花壇（木枠の箱）。花は咲き終わって、いまは土と枯れた茎だけ。春に、また芽が出る。"
        end
        return "花壇（木枠の箱）。いまは土と枯れた茎だけ。雪の無い日が重なると、芽が出る。"
    end

    -- DebugFlowers {stage = 0〜3, ended = true} … 段階を決め打ちにする／{clear = true} … 決め打ちをやめる／{} … 今の状態を返す／
    -- {sim = {{from, to, depth}, ...}, untils = {時刻, ...}} … 作った記録（from から to まで 1 時間おき）を、
    -- {recs = {{時刻, depth}, ...}, untils = {...}} … 1 件ずつ決めた記録を、まっさらな状態に流して、それぞれの時刻での状態を
    -- 庭の出力に書く（start_garden.py の flower_state と同じ結果になるかを見比べる用。今の庭の花には触らない）。
    -- 庭が動いているときと同じに、細かい刻み（tick 秒おき。既定 3 時間）で「確定 → 仮に数え足す」を繰り返して進める。
    -- late = N を付けると、どの記録も N 秒遅れて届いたことにする（遅れて届いた記録を取りこぼさないかを見る）。
    -- margin = N を付けると、weather_log と同じに「一つ前に数えた時刻の N 秒前」より古い記録を見せない
    snowHooks.debugFlowers = function(player, inputData)
        local d = type(inputData) == "table" and inputData or {}
        if (type(d.sim) == "table" or type(d.recs) == "table") and type(d.untils) == "table" then
            local items = {}
            for _, run in ipairs(d.sim or {}) do
                local t = tonumber(run[1])
                while t and t < tonumber(run[2]) do
                    table.insert(items, { t = t, snow_depth_cm = tonumber(run[3]) or 0 })
                    t = t + 3600
                end
            end
            for _, r in ipairs(d.recs or {}) do
                table.insert(items, { t = tonumber(r[1]), snow_depth_cm = tonumber(r[2]) or 0 })
            end
            table.sort(items, function(x, y) return x.t < y.t end)
            local tick = math.max(60, tonumber(d.tick) or 3 * 3600)
            local late = math.max(0, tonumber(d.late) or 0)
            local margin = tonumber(d.margin)
            local prevT = nil -- 一つ前に数えた時刻（雪玉を最後に溶かした時刻にあたる）
            local mlo = 1 -- margin を付けたときに見せる、いちばん古い記録
            local out = {}
            -- untils は古い順。同じ状態を進めながら、それぞれの時刻での様子を書き出す
            local s2 = { ended = false, grow = FLOWER_BLOOM, year = nil, at = (items[1] and items[1].t or 0) - FLOWER_SETTLE }
            local t = s2.at + FLOWER_SETTLE
            local lo = 1 -- items[lo] は、確定した時刻（s2.at）に効いている記録（それより前は、もう数えない）
            for _, untilT in ipairs(d.untils) do
                untilT = tonumber(untilT)
                local v = s2
                while true do
                    t = math.min(t, untilT)
                    while items[lo + 1] and items[lo + 1].t <= s2.at do lo = lo + 1 end
                    local seen = {} -- その時刻までに届いている記録（late 秒遅れて届く）
                    local first = lo
                    if margin then -- weather_log と同じに、古い記録を見せない（確定した時刻に効いている記録が入るとは限らない）
                        while prevT and items[mlo] and items[mlo].t < prevT - margin do mlo = mlo + 1 end
                        first = mlo
                    end
                    for k = first, #items do
                        if items[k].t + late > t then break end
                        table.insert(seen, items[k])
                    end
                    v = advance(s2, seen, t)
                    prevT = t
                    if t >= untilT then break end
                    t = t + tick
                end
                table.insert(out, tostring(v.ended) .. "/" .. string.format("%.0f", v.grow) .. "/" .. tostring(v.year))
            end
            print("[flowers-sim] " .. table.concat(out, " "))
            setResult(player, "FlowersDebug:sim:" .. #out)
            return
        end
        if d.clear then
            forced = nil
        elseif tonumber(d.stage) then
            forced = { stage = clampValue(math.floor(tonumber(d.stage)), 0, 3), ended = d.ended == true }
        end
        local state = "FlowersDebug:stage=" .. stageNow() .. ":loaded=" .. tostring(st.loaded) .. ":ended=" .. tostring(view.ended)
            .. ":growDays=" .. string.format("%.3f", view.grow / 86400) .. ":year=" .. tostring(view.year)
            .. ":settledAt=" .. tostring(st.at) .. ":forced=" .. tostring(forced ~= nil)
        print("[flowers-debug] " .. state)
        setResult(player, state)
    end
end

local function computeSky()
    local now = os.time()
    local sunAlt, sunAz, moonAlt, moonAz, phase = skyBodies(now)
    local w = lastWeather()
    local fresh = knownWeather() ~= nil
    local o = weatherOvercast(w)
    local night = math.min(1, math.max(0, (2 - sunAlt) / 10))
    local dayPhase
    if sunAlt >= 7 then
        dayPhase = "day"
    elseif sunAlt <= -8 then
        dayPhase = "night"
    elseif sunAz % 360 < 180 then
        dayPhase = "dawn"
    else
        dayPhase = "dusk"
    end
    local cover, depth = snowCover(w)
    local temp = w and tonumber(w.temp_c) or nil
    local sunshine = nil -- 夜は日が差していない（最後の天気が昼のままでも）
    if w then
        sunshine = sunAlt > 0 and w.sunny == true
    end
    return {
        LocalTime = os.date("!%Y-%m-%d %H:%M", now + JST_OFFSET),
        DayPhase = dayPhase,
        SunAltitude = round(sunAlt, 1),
        SunAzimuth = round(sunAz % 360, 1),
        SunVisible = sunAlt > 0.5 and o < 0.5,
        MoonUp = moonAlt > 0.5,
        MoonVisible = moonAlt > 0.5 and o < 0.7 and not snowHooks.moonIsNew(phase),
        -- 新月の前後か。空の一行は、丸めた MoonPhaseDeg で決め直さずに、この値を見る
        -- （Codex 2 巡目: 11.98 度が 12.0 度に丸まり、空の一行だけ「雲の向こう」と言っていた）
        MoonNew = snowHooks.moonIsNew(phase),
        MoonAltitude = round(moonAlt, 1),
        MoonAzimuth = round(moonAz % 360, 1),
        MoonPhaseDeg = round(phase, 1),
        MoonPhase = moonPhaseName(phase),
        MoonIllumination = round((1 - math.cos(phase * DEG)) / 2, 2),
        StarsVisible = math.min(1, math.max(0, (night - 0.4) / 0.6)) * (1 - o) > 0.02,
        -- 天気の値は、一度も分かっていなければ載せない（nil の属性は消える）
        WeatherKey = w and tostring(w.key or "clear") or nil,
        WeatherSub = w and w.sub and tostring(w.sub) or nil,
        CloudCover = w and tonumber(w.cloud) or nil,
        WindKmh = w and tonumber(w.wind_kmh) or nil,
        WindDir = w and tonumber(w.wind_dir) or nil,
        TemperatureC = temp,
        Sunshine = sunshine,
        SnowDepthCm = w and depth or nil,
        SnowCover = round(cover, 2),
        FlowersHidden = cover >= SNOW_HIDE_FROM,
        FlowerStage = snowHooks.flowerStage(), -- 花の季節の段階（0 花が無い・1 芽・2 つぼみ・3 花）
        -- 木の一年（「柚子の実と芽」の節の fruitHooks）。遠くの林を、絵の側がこの 2 つで塗る
        SeasonDay = fruitHooks.seasonDay and fruitHooks.seasonDay() or nil,
        LeafCalendar = fruitHooks.LEAF_CALENDAR and table.concat(fruitHooks.LEAF_CALENDAR, ",") or nil,
        GrassTone = fruitHooks.grassTone and fruitHooks.grassTone() or nil, -- 芝と野原の一年（草の色）
        -- 丘の畑と山の雪（同じ節）。遠くが見えるかは、絵の側の霧・山のかすみと同じ区切り
        HillFields = fruitHooks.hillFields and fruitHooks.hillFields() or nil,
        MountainSnow = fruitHooks.mountainSnow and fruitHooks.mountainSnow() or nil,
        FarSeen = fruitHooks.farSeen and fruitHooks.farSeen(w, dayPhase) or nil,
        SnowPlay = cover >= SNOW_HIDE_FROM,
        WeatherSource = w and tostring(w.source or "") or nil,
        WeatherFetchedAt = w and tostring(w.fetched_at or "") or nil,
        -- ここから下は属性に載せない
        _sunAlt = sunAlt,
        _fresh = fresh,
        _growCover = fresh and cover or 0, -- 転がして大きくなる量（天気が古い間は大きくならない）
    }
end

-- 属性に載せる名前。このエンジンは SetAttribute(k, nil) で属性を消せず null が残るので、値が nil の名前は書かない
-- （一度も分からなければ載らず、途中で値が欠けたら最後の値のまま残る）
local SKY_KEYS = {
    "LocalTime", "DayPhase", "SunAltitude", "SunAzimuth", "SunVisible",
    "MoonUp", "MoonVisible", "MoonNew", "MoonAltitude", "MoonAzimuth", "MoonPhaseDeg", "MoonPhase", "MoonIllumination", "StarsVisible",
    "WeatherKey", "WeatherSub", "CloudCover", "WindKmh", "WindDir", "TemperatureC", "Sunshine",
    "SnowDepthCm", "SnowCover", "FlowersHidden", "FlowerStage", "SeasonDay", "LeafCalendar", "GrassTone", "SnowPlay", "WeatherSource", "WeatherFetchedAt",
    "HillFields", "MountainSnow", "FarSeen", -- 丘の畑と山の雪
    "GroundFrost", "GroundPuddles", "GroundIce", "Rainbow", "RainbowDir", "MorningMist", "DiamondDust", "RimeIce", -- 空と地面に起きること
    "Flock", "FlockKind", "FlockCount", "FlockAt", -- 虫と渡り鳥（渡り鳥の群れ）
    "Text", -- 空の日本語の一行（体の属性では SkyText）
}

local function publishSky()
    skyNow = computeSky()
    -- 空と地面に起きること（霜・水たまり・虹・朝もや。「空と地面に起きること」の節）。作れなくても、空は載せる
    if fruitHooks.groundSky then
        local okGround, ground = pcall(fruitHooks.groundSky, lastWeather(), skyNow, os.time())
        if not (okGround and type(ground) == "table") then
            if not fruitHooks.groundErrorSaid then
                fruitHooks.groundErrorSaid = true
                textHooks.problem("GroundError", tostring(ground))
            end
            ground = fruitHooks.groundNone()
        end
        for k, v in pairs(ground) do
            skyNow[k] = v
        end
        -- 霧氷を、葉の落ちた庭の木に載せる
        if fruitHooks.rimeTrees then
            pcall(fruitHooks.rimeTrees, skyNow.RimeIce == true)
        end
    end
    -- 虫と渡り鳥（蝶・とんぼ・蛍・渡り鳥の群れ。「虫と渡り鳥」の節）。作れなくても、空は載せる
    if fruitHooks.passersSky then
        local okPassers, passers = pcall(fruitHooks.passersSky, lastWeather(), skyNow, os.time())
        if not (okPassers and type(passers) == "table") then
            if not fruitHooks.passersErrorSaid then
                fruitHooks.passersErrorSaid = true
                textHooks.problem("PassersError", tostring(passers))
            end
            passers = fruitHooks.passersNone()
        end
        for k, v in pairs(passers.sky) do
            skyNow[k] = v
        end
        -- 来ている物を、花壇・池・芝生・柵の柱に載せる
        pcall(fruitHooks.passersApply, passers)
    end
    if textHooks.sky then
        local ok, text = pcall(textHooks.sky, skyNow)
        skyNow.Text = ok and text or nil
    end
    for _, k in ipairs(SKY_KEYS) do
        if skyNow[k] ~= nil then
            skyMarker:SetAttribute(k, skyNow[k])
        end
    end
    -- 雪に埋もれた柚子の芽（「柚子の実と芽」の節）: 花が雪に隠れるかどうかが変わったその回に、芽の Absent も合わせる
    -- （別の見回りに任せると、積雪が変わった直後の観察で、雪の下の芽が一覧や絵に出てしまう）
    if fruitHooks.sproutSnowAll then
        pcall(fruitHooks.sproutSnowAll)
    end
    -- 家の窓から見える庭の様子（文は「家の窓から見える庭」の節が作る。見える物が無い・作れないときは空文字）。
    -- 体の属性には載せない（庭にいる間は、見回せば分かる）
    if textHooks.window then
        local okWindow, windowText = pcall(textHooks.window, skyNow)
        if not okWindow and not textHooks.windowErrorSaid then
            textHooks.windowErrorSaid = true
            textHooks.problem("WindowTextError", tostring(windowText))
        end
        local value = okWindow and type(windowText) == "string" and windowText or ""
        if skyMarker:GetAttribute("WindowText") ~= value then
            skyMarker:SetAttribute("WindowText", value)
        end
    end
    for _, player in ipairs(Players:GetPlayers()) do
        for _, k in ipairs(SKY_KEYS) do
            if skyNow[k] ~= nil then
                player:SetAttribute("Sky" .. k, skyNow[k])
            end
        end
    end
end
publishSky()

--------------------------------------------------------------------------------
-- 冬の雪のおもちゃ（雪玉・転がして大きく・雪だるま。2026-11-06 カノン採用）
--------------------------------------------------------------------------------
-- 雪があるとき（花が雪に隠れるのと同じ積雪 約 2.5cm 以上）だけ、足もとの雪から雪玉を作れる。
-- 雪玉は積み木と同じく Pickup / Place / Throw / Kick できる。投げた雪玉は何かに当たると崩れて消える。
-- 転がすと大きくなり、大きい雪玉に一回り小さい雪玉を置くと雪だるまになる。
-- 作った物は保存庫（"snow"）に残し、庭を起動し直しても戻す。暖かい日・日の当たる日に少しずつ小さくなり、
-- 雪の無い季節には何日もかけずに（1日ほどで）消える。
-- 天気が分からない間（台本が止まって3時間より古い）は凍らせる: 溶けない・転がしても大きくならない。
-- 雪玉を作れるかは最後に分かっていた積雪で決め、持つ・置く・投げる・雪だるまはいつも通り。
-- 庭が止まっていた間や、天気が分からなかった間の分は、あとからまとめて溶かさない。
local SNOWBALL_START = 0.6 -- 作ったときの直径
local SNOWBALL_MAX = 2.4 -- 転がして大きくできる直径の上限
local SNOWBALL_HOLD_MAX = 1.2 -- これより大きい雪玉は持てない
local SNOWBALL_MIN = 0.2 -- 溶けてこれより小さくなったら消える
local SNOW_DENSITY = 3.0 -- 直径 0.6 で重さ 0.34（積み木 0.3 と同じくらい）。2.4 だと 22 で、蹴ってもあまり動かない
local SNOW_COLOR = Color3.fromRGB(246, 249, 255)
local SNOW_ROLL_GROWTH = 0.04 -- 転がした距離 1 あたり、半径の二乗が増える量（雪が一面のとき）
local SNOW_ROLL_SPEED = 6 -- 転がしている間の歩く速さ
local SNOW_ROLL_DECEL = 6 -- 蹴った雪玉は毎秒これだけ遅くなる（ボールより早く止まる）
local SNOWMAN_RATIO_MIN, SNOWMAN_RATIO_MAX = 0.35, 0.95 -- 上の雪玉 / 下の雪玉 の直径の比
local SNOW_SAVE_SECONDS = 30
local SNOW_BREAK_DELAY = 0.25 -- 投げた雪玉が当たってから崩れるまで（その間に勢いが相手へ伝わる）

local snowObjects = {} -- part -> true
local snowFlying = {} -- 投げた雪玉 -> 投げた時刻
local rollingByPlayer = {}
local snowLoaded = false -- 保存庫から戻し終えるまでは書かない（前の起動の分を空で上書きしないため）
local snowDirty = false
local lastMeltAt = os.time()

local function snowPlayable()
    return skyNow ~= nil and skyNow.SnowPlay == true
end

local function nextSnowName(prefix)
    local n = 1
    while findWorkspaceChild(prefix .. n) or findWorkspaceChild(prefix .. n .. "_Base") do
        n = n + 1
    end
    return prefix .. n
end

-- 体（キャラクターの Model）の部品か。Parent と Workspace を == で比べても一致しないので、Humanoid の有無で見る
local function isCharacterPart(part)
    local parent = part.Parent
    return parent ~= nil and parent:FindFirstChild("Humanoid") ~= nil
end

local function breakSnowball(ball)
    if ball.Parent then
        snowObjects[ball] = nil
        snowFlying[ball] = nil
        destroyBlock(ball)
        snowDirty = true
    end
end

local function createSnowball(name, diameter, position)
    local ball = Instance.new("Part")
    ball.Name = name
    ball.Shape = Enum.PartType.Ball
    ball.Size = Vector3.new(diameter, diameter, diameter)
    ball.Position = position
    ball.Anchored = false
    ball.Material = Enum.Material.SmoothPlastic
    ball.Color = SNOW_COLOR
    ball.CustomPhysicalProperties = PhysicalProperties.new(SNOW_DENSITY, 0.9, 0.0, 1.0, 1.0)
    setPickupMetadata(ball, "Snow", "Snowball")
    ball:SetAttribute("SnowDiameter", round(diameter, 2))
    ball.Parent = Workspace
    trackedBlocks[ball] = true
    snowObjects[ball] = true
    -- 投げた雪玉は、何かに当たるか地面に落ちると崩れて消える。
    -- ぶつかった勢いが相手に伝わってから消えるよう、少しだけ待つ
    ball.Touched:Connect(function(other)
        local thrownAt = snowFlying[ball]
        if not thrownAt or os.clock() - thrownAt < 0.05 then return end
        if not other or isCharacterPart(other) then return end -- 体（キャラクターの部品）は数えない
        snowFlying[ball] = nil
        task.delay(SNOW_BREAK_DELAY, function() breakSnowball(ball) end)
    end)
    snowDirty = true
    return ball
end

local function setSnowDiameter(ball, d)
    ball.Size = Vector3.new(d, d, d)
    ball:SetAttribute("SnowDiameter", round(d, 2))
end

local function feetOf(hrp)
    return hrp.Position.Y - FEET_OFFSET
end

-- 足もとの雪から雪玉を作って手に持つ
local function makeSnowball(player)
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        setResult(player, "MakeSnowballFailed:NoBody")
        return
    end
    if heldBlocksByPlayer[player] then
        setResult(player, "MakeSnowballFailed:Holding")
        return
    end
    if not snowPlayable() then
        setResult(player, "MakeSnowballFailed:NoSnow")
        return
    end
    if feetOf(hrp) > 0.4 then
        setResult(player, "MakeSnowballFailed:NotOnGround")
        return
    end
    local ball = createSnowball(nextSnowName("Snowball_"), SNOWBALL_START, hrp.Position + HOLD_OFFSET)
    ball.CanCollide = false
    heldBlocksByPlayer[player] = ball
    setPlayerBlockState(player, ball)
    setResult(player, "MakeSnowballSuccess:" .. ball.Name)
end

-- 雪だるまをほどいて、二つの雪玉に戻す（どちらかを持ち上げたとき）
local function dissolveSnowman(part)
    local id = part:GetAttribute("SnowmanId")
    if not id then return end
    local role = part:GetAttribute("SnowmanPart")
    local parts = {}
    for other in pairs(snowObjects) do
        if other.Parent and other:GetAttribute("SnowmanId") == id then
            table.insert(parts, other)
        end
    end
    for _, p in ipairs(parts) do
        p:SetAttribute("SnowmanId", nil)
        p:SetAttribute("SnowmanPart", nil)
        p.Name = nextSnowName("Snowball_")
        if p ~= part then
            p.Anchored = false
        end
    end
    -- 拾った文で「頭（Snowball_2）を持った・胴は Snowball_1 に戻った」と両方の名前を言うため（takeBlock が読む）
    local others = {}
    for _, p in ipairs(parts) do
        if p ~= part then table.insert(others, p.Name) end
    end
    snowHooks.lastDissolved = { part = part, role = role or "", other = others[1] or "" }
    snowDirty = true
end

-- 置き終わった雪玉が、一回り大きい雪玉のてっぺんに乗っていれば雪だるまにする
local function tryFormSnowman(head, player)
    if not snowObjects[head] or head:GetAttribute("SnowmanId") then return end
    local dh = head.Size.X
    local hp = head.Position
    for base in pairs(snowObjects) do
        if base ~= head and base.Parent and not base:GetAttribute("SnowmanId") then
            local db = base.Size.X
            local bp = base.Position
            local ratio = dh / db
            local offset = math.sqrt((hp.X - bp.X) ^ 2 + (hp.Z - bp.Z) ^ 2)
            local gap = (hp.Y - dh / 2) - (bp.Y + db / 2)
            if ratio >= SNOWMAN_RATIO_MIN and ratio <= SNOWMAN_RATIO_MAX and offset < db * 0.3 and math.abs(gap) < 0.2 then
                local id = nextSnowName("Snowman_")
                local face = Vector3.new(0, 0, -1)
                local hrp = player and getHumanoidRootPart(player)
                if hrp then
                    local v = Vector3.new(hrp.Position.X - bp.X, 0, hrp.Position.Z - bp.Z)
                    if v.Magnitude > 0.01 then face = v.Unit end
                end
                base.Anchored = true
                base.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
                base.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
                base.CFrame = CFrame.lookAt(bp, bp + face)
                head.Anchored = true
                local headPos = Vector3.new(bp.X, bp.Y + db / 2 + dh / 2, bp.Z)
                head.CFrame = CFrame.lookAt(headPos, headPos + face)
                base.Name = id .. "_Base"
                head.Name = id .. "_Head"
                for _, p in ipairs({ base, head }) do
                    p:SetAttribute("SnowmanId", id)
                end
                base:SetAttribute("SnowmanPart", "base")
                head:SetAttribute("SnowmanPart", "head")
                -- 作ったときの体の大きさ（窓から見える文が「作ったときより小さくなっている」と書くのに使う）
                base:SetAttribute("BuiltD", round(db, 4))
                snowDirty = true
                return id
            end
        end
    end
    return nil
end

-- 雪玉を転がして大きくする。to（または toward）= 雪玉を転がしていく先 [x, y, z]
local function cancelRoll(player, result)
    local st = rollingByPlayer[player]
    if not st then return end
    rollingByPlayer[player] = nil
    local ball = st.ball
    if ball.Parent then
        ball.Anchored = false
        ball.CanCollide = true
        ball.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        ball.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    end
    local humanoid = getHumanoid(player)
    if humanoid then
        humanoid.WalkSpeed = 16
        if result then humanoid:CancelMoveTo() end
    end
    cancelPath(player)
    if result then
        setResult(player, result)
    end
    snowDirty = true
end

local function rollSnowball(player, inputData)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    if not hrp or not humanoid then
        setResult(player, "RollFailed:NoBody")
        return
    end
    if type(inputData) ~= "table" then
        setResult(player, "RollFailed:MissingTarget")
        return
    end
    local ball
    if inputData.name ~= nil then
        ball = findWorkspaceChild(tostring(inputData.name))
    elseif inputData.position ~= nil then
        local pos = parsePosition(inputData.position)
        ball = pos and findNearestBlock(pos, 1.5 + SNOWBALL_MAX / 2) or nil
    end
    if not ball or not snowObjects[ball] then
        setResult(player, "RollFailed:NoSnowball")
        return
    end
    if heldBlocksByPlayer[player] == ball then
        setResult(player, "RollFailed:Holding")
        return
    end
    if ball:GetAttribute("SnowmanId") then
        setResult(player, "RollFailed:Snowman")
        return
    end
    if ball.Anchored then
        setResult(player, "RollFailed:NotSettled")
        return
    end
    if not snowPlayable() then
        setResult(player, "RollFailed:NoSnow")
        return
    end
    local dest = parsePosition(inputData.to or inputData.toward)
    if not dest then
        setResult(player, "RollFailed:MissingTo")
        return
    end
    local bp = ball.Position
    local dx, dz = dest.X - bp.X, dest.Z - bp.Z
    local dist = math.sqrt(dx * dx + dz * dz)
    if dist < 0.1 then
        setResult(player, "RollFailed:AlreadyThere")
        return
    end
    local dir = Vector3.new(dx / dist, 0, dz / dist)
    -- まず雪玉の後ろ（転がす向きの反対側）へ歩く
    local r = ball.Size.X / 2
    local behind = bp - dir * (PATH_BODY_RADIUS + r + 0.4)
    -- 後ろに体の入る隙間が無いとき（柵や壁の際）は、先に雪玉の前へ回り、転がす向きへ引き寄せてから後ろへ回る。
    -- 隙間ができるまで 0.25 ずつ前へずらして、体の入る箱（芝生・野原・雪玉・体は数えない）に何も無い所を探す。
    -- 箱は道を引くときの余裕（PATH_CLEARANCE＋升目の半分）の広さ。引き寄せる間に雪玉が大きくなる分も見込む
    local function roomFor(shift)
        local rr = math.min(SNOWBALL_MAX / 2, math.sqrt(r * r + SNOW_ROLL_GROWTH * shift))
        local at = bp + dir * shift - dir * (PATH_BODY_RADIUS + rr + 0.4)
        local op = OverlapParams.new()
        op.FilterType = Enum.RaycastFilterType.Exclude
        op.FilterDescendantsInstances = { ball, player.Character }
        local feet = bp.Y - r
        local hits = Workspace:GetPartBoundsInBox(CFrame.new(at.X, feet + 2.6, at.Z),
            Vector3.new((PATH_CLEARANCE + PATH_CELL / 2) * 2, 4.8, (PATH_CLEARANCE + PATH_CELL / 2) * 2), op)
        for _, hit in ipairs(hits) do
            if hit:IsA("BasePart") and hit.CanCollide and not isCharacterPart(hit)
                and hit.Name ~= "Lawn" and hit.Name ~= "Meadow" then
                return false
            end
        end
        return true
    end
    if not roomFor(0) then
        local shift
        for i = 1, 16 do
            if i * 0.25 >= dist then break end
            if roomFor(i * 0.25) then
                shift = i * 0.25 + 0.1
                break
            end
        end
        if shift then
            local front = bp + dir * (PATH_BODY_RADIUS + r + 0.4)
            cancelRoll(player, nil)
            local okF, resF = walkAlongPath(player, humanoid, Vector3.new(front.X, bp.Y, front.Z))
            if not okF then
                setResult(player, "RollFailed:" .. resF)
                return
            end
            rollingByPlayer[player] = {
                ball = ball, dir = dir, start = bp, dest = dest, total = dist,
                along = 0, phase = "pullApproach", front = front, shift = math.min(shift, dist - 0.05),
                lastProgressAt = os.clock(), best = math.huge, rolled = 0,
            }
            setResult(player, "RollStarted")
            return
        end
    end
    cancelRoll(player, nil)
    local ok, res = walkAlongPath(player, humanoid, Vector3.new(behind.X, bp.Y, behind.Z))
    if not ok then
        setResult(player, "RollFailed:" .. res)
        return
    end
    rollingByPlayer[player] = {
        ball = ball, dir = dir, start = bp, dest = dest, total = dist,
        along = 0, phase = "approach", behind = behind,
        lastProgressAt = os.clock(), best = math.huge, rolled = 0,
    }
    setResult(player, "RollStarted")
end

-- 転がしている雪玉の先に物があるか（地面と、乗っている物の上面より低い物は数えない）
local function rollBlockedBy(ball, center, radius, player)
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { ball }
    -- 少しでもめり込んだまま止めると、手を離したときに押し出されて転がっていくので、余裕を見て止める
    local hits = Workspace:GetPartBoundsInRadius(center, radius + 0.03, params)
    for _, hit in ipairs(hits) do
        if hit:IsA("Part") and not isCharacterPart(hit) and hit.CanCollide and hit ~= ball then
            local top = hit.Position.Y + hit.Size.Y / 2
            if top > center.Y - radius + 0.15 then
                return hit.Name
            end
        end
    end
    return nil
end

local function stepRolling(player, st, dt)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    local ball = st.ball
    if not hrp or not humanoid or not ball.Parent then
        rollingByPlayer[player] = nil
        return
    end
    local p = hrp.Position
    -- 体の動いた分だけ、雪玉を st.start から st.dir の向きへ want まで進めて大きくする。何かに当たれば止めて false
    local function advance(want)
        if want <= st.along + 0.001 then return true end
        local r = ball.Size.X / 2
        local step = want - st.along
        local cover = skyNow and skyNow._growCover or 0
        local newR = math.min(SNOWBALL_MAX / 2, math.sqrt(r * r + SNOW_ROLL_GROWTH * cover * step))
        local center = st.start + st.dir * want
        center = Vector3.new(center.X, feetOf(hrp) + newR, center.Z)
        local blocker = rollBlockedBy(ball, center, newR, player)
        if blocker then
            cancelRoll(player, "RollStopped:Blocked:" .. blocker .. ":" .. round(ball.Size.X, 2))
            return false
        end
        st.along = want
        st.rolled = st.rolled + step
        st.lastProgressAt = os.clock()
        setSnowDiameter(ball, newR * 2)
        -- 進む向きを前にして、横の軸まわりに転がった分だけ回す（見た目のため）
        ball.CFrame = CFrame.lookAt(center, center + st.dir) * CFrame.Angles(-st.rolled / newR, 0, 0)
        return true
    end
    if st.phase == "pullApproach" then
        -- 雪玉の前に着いたら、転がす向きへ歩きながら雪玉を引き寄せる
        if activePaths[player] then return end
        local d = math.sqrt((p.X - st.front.X) ^ 2 + (p.Z - st.front.Z) ^ 2)
        if d > 0.9 then
            cancelRoll(player, "RollFailed:CannotReach")
            return
        end
        st.phase = "pull"
        ball.Anchored = true
        ball.CanCollide = false
        humanoid.WalkSpeed = SNOW_ROLL_SPEED
        st.pullFrom = (p.X - st.start.X) * st.dir.X + (p.Z - st.start.Z) * st.dir.Z
        local to = p + st.dir * (st.shift + MOVE_TO_STOP_SHORT + 0.1)
        humanoid:MoveTo(Vector3.new(to.X, p.Y, to.Z))
        st.lastProgressAt = os.clock()
        return
    end
    if st.phase == "pull" then
        local bodyAlong = (p.X - st.start.X) * st.dir.X + (p.Z - st.start.Z) * st.dir.Z
        if not advance(math.min(st.shift, bodyAlong - st.pullFrom)) then return end
        if st.along >= st.shift - 0.02 then
            -- 引き寄せ終わり。ここからはいつもどおり、雪玉の後ろへ回って押す
            local bp2 = ball.Position
            local rest = (st.dest.X - bp2.X) * st.dir.X + (st.dest.Z - bp2.Z) * st.dir.Z
            if rest < 0.1 then
                cancelRoll(player, "RollDone:" .. round(ball.Size.X, 2))
                return
            end
            ball.Anchored = false
            ball.CanCollide = true
            ball.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
            ball.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
            humanoid.WalkSpeed = 16
            st.start, st.total, st.along = bp2, rest, 0
            st.behind = bp2 - st.dir * (PATH_BODY_RADIUS + ball.Size.X / 2 + 0.4)
            local ok, res = walkAlongPath(player, humanoid, Vector3.new(st.behind.X, bp2.Y, st.behind.Z))
            if not ok then
                cancelRoll(player, "RollFailed:" .. res)
                return
            end
            st.phase = "approach"
            st.lastProgressAt = os.clock()
        elseif os.clock() - st.lastProgressAt > 1.5 then
            cancelRoll(player, "RollStopped:Stuck:" .. round(ball.Size.X, 2))
        end
        return
    end
    if st.phase == "approach" then
        if activePaths[player] then return end
        local d = math.sqrt((p.X - st.behind.X) ^ 2 + (p.Z - st.behind.Z) ^ 2)
        if d > 0.9 then
            cancelRoll(player, "RollFailed:CannotReach")
            return
        end
        st.phase = "push"
        ball.Anchored = true
        ball.CanCollide = false
        humanoid.WalkSpeed = SNOW_ROLL_SPEED
        -- 体の MoveTo は 0.5 手前で止まるので、その分先を指す
        local stopAt = st.dest - st.dir * (PATH_BODY_RADIUS + ball.Size.X / 2 + 0.05) + st.dir * MOVE_TO_STOP_SHORT
        humanoid:MoveTo(Vector3.new(stopAt.X, p.Y, stopAt.Z))
        st.lastProgressAt = os.clock()
        return
    end
    -- 体の前に雪玉を置き、進んだ分だけ大きくする
    local r = ball.Size.X / 2
    local bodyAlong = (p.X - st.start.X) * st.dir.X + (p.Z - st.start.Z) * st.dir.Z
    if not advance(math.min(st.total, bodyAlong + PATH_BODY_RADIUS + r + 0.05)) then return end
    if st.along >= st.total - 0.02 then
        cancelRoll(player, "RollDone:" .. round(ball.Size.X, 2))
    elseif os.clock() - st.lastProgressAt > 1.5 and st.along >= st.total - 0.6 then
        -- 大きくなった分だけ体が手前で止まったときは、着いたことにする
        cancelRoll(player, "RollDone:" .. round(ball.Size.X, 2))
    elseif os.clock() - st.lastProgressAt > 1.5 then
        cancelRoll(player, "RollStopped:Stuck:" .. round(ball.Size.X, 2))
    end
end

-- 蹴った雪玉は、ボールより早く止まる
local function slowRollingSnowballs(dt)
    for ball in pairs(snowObjects) do
        if ball.Parent and not ball.Anchored and ball.CanCollide then
            local v = ball.AssemblyLinearVelocity
            local speed = math.sqrt(v.X * v.X + v.Z * v.Z)
            if speed > 0.01 and math.abs(v.Y) < 0.6 then
                local ratio = math.max(0, speed - SNOW_ROLL_DECEL * dt) / speed
                ball.AssemblyLinearVelocity = Vector3.new(v.X * ratio, v.Y, v.Z * ratio)
                ball.AssemblyAngularVelocity = ball.AssemblyAngularVelocity * ratio
            end
        end
    end
end

RunService.Heartbeat:Connect(function(dt)
    for _, t in ipairs(thrownBlocks) do
        if snowObjects[t.block] and not snowFlying[t.block] then
            snowFlying[t.block] = os.clock()
        end
    end
    for player, st in pairs(rollingByPlayer) do
        stepRolling(player, st, dt)
    end
    slowRollingSnowballs(dt)
end)

-- 溶ける速さ（直径が1日に減る量）。天気 w（天気の記録の1件）のもとで、時刻 t に。
-- 気温が0度を超えると溶け、日が当たっている間も少し溶ける
-- （ただし真冬の晴れた日に消えていかないよう、日差しで溶けるのは氷点下3度より暖かいときだけ）。
-- 雪の無い季節（積雪 0.5cm 未満）は地面からも溶けて、1日ほどで消える
local function meltPerDay(w, t)
    if type(w) ~= "table" then return 0 end
    local rate = 0
    local temp = tonumber(w.temp_c)
    if temp and temp > 0 then
        rate = rate + 0.08 * temp
    end
    local sunAlt = skyBodies(t or os.time())
    if sunAlt > 0 and (w.sunny == true or w.key == "clear") and (temp == nil or temp > -3) then
        rate = rate + 0.1
    end
    if (tonumber(w.snow_depth_cm) or 0) < 0.5 then
        rate = (rate + 0.3) * 2
    end
    return rate
end

-- 天気の記録（保存庫の "weather_log"。天気の台本が取るたびに足す。時刻順）で、from から to までに溶ける量を数える。
-- 庭が動いている間も、止まっていた間の追いつきも、同じこれで数える（溶け方の元は、いつも記録にあるその時の天気）。
-- 一つの記録が効くのは次の記録まで、ただし長くても3時間。記録の無い間（PC ごと止まっていた間など）は凍らせたまま
snowHooks.weatherLog = nil -- 読めるまでは溶かさない（溶かした時刻も進めない）
snowHooks.meltLossBetween = function(from, to)
    local items = snowHooks.weatherLog or {}
    local loss = 0
    for i, rec in ipairs(items) do
        local t0 = tonumber(rec.t)
        if t0 then
            local nextT = items[i + 1] and tonumber(items[i + 1].t) or math.huge
            local a = math.max(from, t0)
            local b = math.min(to, nextT, t0 + 3 * 3600)
            while a < b do -- 日の高さが変わるので、15分ずつ区切る
                local e = math.min(b, a + 900)
                loss = loss + meltPerDay(rec, (a + e) / 2) * (e - a) / 86400
                a = e
            end
        end
    end
    return loss
end

-- 直径を loss だけ減らす
local function meltSnow(loss)
    if loss <= 0 then return end
    local snowmen = {}
    for ball in pairs(snowObjects) do
        if ball.Parent then
            local id = ball:GetAttribute("SnowmanId")
            if id then
                snowmen[id] = snowmen[id] or {}
                snowmen[id][ball:GetAttribute("SnowmanPart")] = ball
            else
                local d = ball.Size.X - loss
                if d < SNOWBALL_MIN then
                    breakSnowball(ball)
                else
                    local held = false
                    for _, hb in pairs(heldBlocksByPlayer) do if hb == ball then held = true end end
                    setSnowDiameter(ball, d)
                    if not held and not ball.Anchored then
                        ball.Position = ball.Position - Vector3.new(0, loss / 2, 0)
                    end
                end
            end
        end
    end
    for _, parts in pairs(snowmen) do
        local base, head = parts.base, parts.head
        if base then
            local db = base.Size.X - loss
            local bottom = base.Position.Y - base.Size.Y / 2
            if db < SNOWBALL_MIN then
                breakSnowball(base)
                base = nil
            else
                local look = base.CFrame.LookVector
                setSnowDiameter(base, db)
                local bpos = Vector3.new(base.Position.X, bottom + db / 2, base.Position.Z)
                base.CFrame = CFrame.lookAt(bpos, bpos + Vector3.new(look.X, 0, look.Z))
            end
        end
        if head then
            local dh = head.Size.X - loss
            if dh < SNOWBALL_MIN then
                breakSnowball(head)
                head = nil
            else
                setSnowDiameter(head, dh)
                if base then
                    local look = head.CFrame.LookVector
                    local hpos = Vector3.new(base.Position.X, base.Position.Y + base.Size.Y / 2 + dh / 2, base.Position.Z)
                    head.CFrame = CFrame.lookAt(hpos, hpos + Vector3.new(look.X, 0, look.Z))
                end
            end
        end
        -- 片方が消えたら、残った方はただの雪玉に戻る
        local left = base or head
        if left and not (base and head) then
            left:SetAttribute("SnowmanId", nil)
            left:SetAttribute("SnowmanPart", nil)
            left.Name = nextSnowName("Snowball_")
            left.Anchored = false
        end
    end
    snowDirty = true
end

local function serializeSnow()
    local items = {}
    for ball in pairs(snowObjects) do
        if ball.Parent then
            local p = ball.Position
            for player, hb in pairs(heldBlocksByPlayer) do
                if hb == ball then
                    local hrp = getHumanoidRootPart(player)
                    if hrp then
                        p = Vector3.new(hrp.Position.X, feetOf(hrp) + ball.Size.Y / 2, hrp.Position.Z) + hrp.CFrame.LookVector * 1.6
                    end
                end
            end
            local look = ball.CFrame.LookVector
            table.insert(items, {
                name = ball.Name, d = round(ball.Size.X, 4),
                x = round(p.X, 3), y = round(p.Y, 3), z = round(p.Z, 3),
                snowman = ball:GetAttribute("SnowmanId"), part = ball:GetAttribute("SnowmanPart"),
                lx = round(look.X, 3), lz = round(look.Z, 3),
                bd = tonumber(ball:GetAttribute("BuiltD")),
            })
        end
    end
    return { items = items, melted_at = lastMeltAt }
end

local function restoreSnow(saved)
    for _, it in ipairs(saved.items or {}) do
        local d = tonumber(it.d)
        if d and d >= SNOWBALL_MIN and not findWorkspaceChild(it.name) then
            local pos = Vector3.new(tonumber(it.x) or 0, tonumber(it.y) or d / 2, tonumber(it.z) or 0)
            local ball = createSnowball(it.name, d, pos)
            if it.snowman then
                ball:SetAttribute("SnowmanId", it.snowman)
                ball:SetAttribute("SnowmanPart", it.part)
                ball.Anchored = true
                local face = Vector3.new(tonumber(it.lx) or 0, 0, tonumber(it.lz) or -1)
                if face.Magnitude < 0.01 then face = Vector3.new(0, 0, -1) end
                ball.CFrame = CFrame.lookAt(pos, pos + face.Unit)
            end
            if tonumber(it.bd) then
                ball:SetAttribute("BuiltD", tonumber(it.bd))
            end
        end
    end
    -- 最後に溶かした時刻から続ける（止まっていた間の分は、天気の記録で追いつく）
    lastMeltAt = tonumber(saved.melted_at) or os.time()
end

-- 保存庫とのやりとり（天気を読む・雪玉を残す）。DataStore は待つ処理なので、別の流れで回す
task.spawn(function()
    pcall(function()
        gardenStore:SetAsync("boot", { at = os.time() })
    end)
    local lastSave = 0
    -- 起動してしばらくは、前の起動の雪玉・天気が写されるのを待って早めに読み直す（start_garden.py が写す）
    local fastUntil = os.time() + 60
    while true do
        local ok, w = pcall(function() return gardenStore:GetAsync("weather") end)
        if ok and type(w) == "table" then
            gardenWeather = w
        end
        -- 庭の場所（書かれていなければ旭川のまま。書かれていれば GardenSky に Place* を載せ、renderer と空の一行が使う）
        local okPlace, pl = pcall(function() return gardenStore:GetAsync("place") end)
        if okPlace and type(pl) == "table" and tonumber(pl.lat) and tonumber(pl.lon) then
            SKY_LAT = tonumber(pl.lat)
            SKY_LON = tonumber(pl.lon)
            if tonumber(pl.tz_offset_hours) then
                JST_OFFSET = math.floor(tonumber(pl.tz_offset_hours) * 3600 + 0.5)
            end
            skyMarker:SetAttribute("PlaceLat", SKY_LAT)
            skyMarker:SetAttribute("PlaceLon", SKY_LON)
            skyMarker:SetAttribute("PlaceName", type(pl.name) == "string" and pl.name or "")
        end
        local okLog, wl = pcall(function() return gardenStore:GetAsync("weather_log") end)
        if okLog and type(wl) == "table" and type(wl.items) == "table" then
            snowHooks.weatherLog = wl.items
        end
        -- 花の季節を、天気の記録で今まで進める（「花の季節」の節）
        local okFlower, errFlower = pcall(snowHooks.flowerTick, os.time())
        if not okFlower and not snowHooks.flowerErrorSaid then
            snowHooks.flowerErrorSaid = true
            textHooks.problem("FlowerStepError", tostring(errFlower))
        end
        if not snowLoaded then
            local ok2, saved = pcall(function() return gardenStore:GetAsync("snow") end)
            if ok2 and type(saved) == "table" then
                restoreSnow(saved)
                snowLoaded = true
                snowDirty = false
            end
        end
        if snowHooks.animalStep then
            local okAnimal, errAnimal = pcall(snowHooks.animalStep, os.time())
            if not okAnimal and not snowHooks.animalErrorSaid then
                snowHooks.animalErrorSaid = true
                textHooks.problem("AnimalStepError", tostring(errAnimal))
            end
        end
        publishSky()
        local now = os.time()
        if snowLoaded and snowHooks.weatherLog then
            local stepFrom = lastMeltAt
            meltSnow(snowHooks.meltLossBetween(lastMeltAt, now))
            lastMeltAt = now
            -- つらら・バケツの氷・足あとも、同じ区切りで進める（「冬の庭」の節）
            if snowHooks.winterStep then
                local okWinter, errWinter = pcall(snowHooks.winterStep, stepFrom, now)
                if not okWinter and not snowHooks.winterErrorSaid then
                    snowHooks.winterErrorSaid = true
                    textHooks.problem("WinterStepError", tostring(errWinter))
                end
            end
            if snowDirty or now - lastSave >= SNOW_SAVE_SECONDS then
                local data = serializeSnow()
                local okSave = pcall(function() gardenStore:SetAsync("snow", data) end)
                if okSave then
                    snowDirty = false
                    lastSave = now
                end
            end
        end
        if not snowLoaded and os.time() < fastUntil then
            task.wait(1)
        else
            task.wait(SKY_UPDATE_SECONDS)
        end
    end
end)

-- 雪玉まわりで、ほかの行動に足す決まり（pickupBlock / kickObject / Place の後 / 入力の頭から呼ぶ）
snowHooks.pickupCheck = function(player, block)
    if snowObjects[block] and block.Size.X > SNOWBALL_HOLD_MAX then
        return "TooBig"
    end
    return nil
end
snowHooks.afterPickup = function(player, block)
    if snowObjects[block] then
        dissolveSnowman(block)
        snowDirty = true
    end
end
snowHooks.kickCheck = function(player, block)
    if block:GetAttribute("SnowmanId") then
        return "Snowman"
    end
    return nil
end
-- 雪玉 head を雪玉 base の上に置いたとき、大きさの釣り合い（SNOWMAN_RATIO_MIN〜MAX）で雪だるまにならないなら、その理由
-- （SnowHeadSmall / SnowHeadBig）。なりそうなとき・雪玉どうしでないとき・下がもう雪だるまのときは nil
snowHooks.snowmanFit = function(head, base)
    if not snowObjects[head] or not base or not snowObjects[base] or base:GetAttribute("SnowmanId") then
        return nil
    end
    local ratio = head.Size.X / base.Size.X
    if ratio < SNOWMAN_RATIO_MIN then return "SnowHeadSmall" end
    if ratio > SNOWMAN_RATIO_MAX then return "SnowHeadBig" end
    return nil
end
snowHooks.afterPlace = function(player, block)
    if snowObjects[block] then
        tryFormSnowman(block, player)
        snowDirty = true
    end
end
snowHooks.onInput = function(player, inputType)
    if inputType ~= "View" and inputType ~= "Roll" and rollingByPlayer[player] then
        cancelRoll(player, nil)
    end
end
snowHooks.makeSnowball = makeSnowball
snowHooks.roll = rollSnowball
snowHooks.debugClock = function(player, inputData)
    -- 確かめ用: いまの天気のまま hours 時間たったことにして溶かす
    local hours = type(inputData) == "table" and tonumber(inputData.hours) or 0
    local log = snowHooks.weatherLog
    local w = (log and log[#log]) or knownWeather()
    meltSnow(meltPerDay(w, os.time()) * hours / 24)
    publishSky()
    setResult(player, "SnowClock:" .. tostring(hours) .. ":" .. round(meltPerDay(w, os.time()), 3))
end
snowHooks.refreshSky = function()
    publishSky()
end

-- [一時的] 登る用の木箱の試し（2026-11-06・Garden セッション機能の依頼）。採用が決まったら整える。
-- DebugCrates {density, size, variants=[[大きさ, 密度], ...]} で置き直せる（測定用）
local CRATE_COLOR = Color3.fromRGB(176, 128, 82)
local function createCrate(name, size, pos, density)
    local old = findWorkspaceChild(name)
    if old then
        releaseBlockReferences(old)
        trackedBlocks[old] = nil
        old:Destroy()
    end
    local crate = Instance.new("Part")
    crate.Name = name
    crate.Size = Vector3.new(size, size, size)
    crate.Position = pos
    crate.Anchored = false
    crate.Material = Enum.Material.Wood
    crate.Color = CRATE_COLOR
    crate.CustomPhysicalProperties = PhysicalProperties.new(density, 0.9, 0.0, 1.0, 1.0)
    setPickupMetadata(crate, "Sand", "Crate")
    crate.Parent = Workspace
    trackedBlocks[crate] = true
    return crate
end

local function layoutCrates(d)
    local G = 0.05
    -- 1辺1.5・密度1000（重さ3375）はカノンが採用（2026-11-06・案A）。歩いてぶつかっても動かず、持てて積める
    local density = tonumber(d.density) or 1000
    local s = tonumber(d.size) or 1.5
    -- 大きさ・重さ違いの並び（測定用）は DebugCrates で variants を渡したときだけ置く
    local variants = d.variants or {}
    for i = 1, 8 do
        local old = findWorkspaceChild("CR_Row_" .. i)
        if old then
            trackedBlocks[old] = nil
            old:Destroy()
        end
    end
    for i, v in ipairs(variants) do
        local vs, vd = tonumber(v[1]), tonumber(v[2])
        createCrate("CR_Row_" .. i, vs, Vector3.new(-9 + (i - 1) * 3.5, G + vs / 2, -20), vd)
    end
    -- 家の +X 側の階段: 1箱（z の手前）＋ 2段（家の横）
    local x = HOUSE.x + HOUSE.eave + 1.95
    createCrate("CR_Step1", s, Vector3.new(x, G + s / 2, 16.6 - s - 0.02), density)
    createCrate("CR_Step2a", s, Vector3.new(x, G + s / 2, 16.6), density)
    createCrate("CR_Step2b", s, Vector3.new(x, G + s * 1.5 + 0.01, 16.6), density)
end
layoutCrates({})

-- [一時的] 歩いて積み木を散らす件の試し（2026-11-06・Garden セッション機能の依頼）
-- DebugMandala {center=[x,z], radius, count, tower=[x,z], height, ball=[x,z]} で並べ直す
local function layoutMandala(d)
    for _, child in ipairs(Workspace:GetChildren()) do
        if string.sub(child.Name, 1, 3) == "MD_" then
            releaseBlockReferences(child); trackedBlocks[child] = nil; child:Destroy()
        end
    end
    local G = 0.05
    local c = d.center or { 0, -12 }
    local r = tonumber(d.radius) or 2.5
    local n = tonumber(d.count) or 12
    local names = { "Pink", "Mint", "Sky", "Cream" }
    for i = 1, n do
        local a = (i - 1) / n * math.pi * 2
        createBlock("MD_Ring_" .. i, Vector3.new(c[1] + r * math.cos(a), G + BLOCK_SIZE / 2 + 0.005, c[2] + r * math.sin(a)), names[(i - 1) % 4 + 1])
    end
    if d.ball then -- ボールを置き直す（試し用）
        local ball = findWorkspaceChild("Ball_1")
        if ball then
            ball.CFrame = CFrame.new(d.ball[1], 0.05 + ball.Size.Y / 2 + 0.01, d.ball[2])
            ball.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
            ball.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
        end
    end
    if d.tower then
        for k = 1, (tonumber(d.height) or 4) do
            createBlock("MD_Tower_" .. k, Vector3.new(d.tower[1], G + BLOCK_SIZE / 2 + (k - 1) * BLOCK_SIZE + 0.005 * k, d.tower[2]), names[(k - 1) % 4 + 1])
        end
    end
end

--------------------------------------------------------------------------------
-- 登る・待つ・まとめて送る行動（2026-11-06 カノン承認）
--------------------------------------------------------------------------------
local handleInput -- 入力ひとつを行う（下の入力の受け口で中身を入れる）

-- 登る（Climb）。跳んでから約 0.06 秒後に上の面へ歩く手順を、道具が持つ。
-- 跳んで届く高さは足もと +2.0 まで（JumpPower 25.3 の実測）。届かなかったら、壁際に張り付いたままにせず元の所へ戻る。
-- 家は軒（家の真ん中から HOUSE.eave）の側からだけ上がれる（正面と裏は屋根のてっぺんまで高さがある）
local CLIMB_MAX_RISE = 2.0
-- 家の軒は、よじ登る分だけ高くまで届く。壁を高くした（2026-12-23）ときに、それまで登れた木箱の積み方（2 段）で
-- 同じように登れるようにするための分で、上の面の高さの増えた分と同じ
local CLIMB_HOUSE_EXTRA = 0.92 + 5.28 * (HOUSE.K - 1)
local CLIMB_HOUSE_SPARE = 1.0 -- 軒のふちに引っかからないよう、届く高さより少し高く跳ぶ
local CLIMB_HOUSE_DELAY = 0.12 -- 家へ跳ぶときの、歩き出しの遅れ（早いと軒の下へもぐり、遅いと届かない。0.09〜0.16 で登れるのを確かめた）
local CLIMB_JUMP_POWER = 25.3 -- ふだんの跳ぶ強さ（体を作る所の JumpPower と同じ）
local CLIMB_JUMP_DELAY = 0.06 -- 歩き出しを遅らせる最小（木箱の段で確かめた値）
local CLIMB_NEAR = PATH_BODY_RADIUS + 1.3 -- 体の中心から物の縁までこの距離以内なら、その場で跳ぶ
local CLIMB_INSET = 0.45 -- 上の面の縁からこれだけ内側へ乗る
local CLIMB_TIMEOUT = 1.6
local climbing = {} -- player -> { parts, top, topY, back, at, rise, bounds }
local jumpMoves = {} -- player -> { target, at }（跳んだ直後の MoveTo。着いたら MoveToReached にする）
local waits = {} -- player -> 待っている印

local function climbOnto(player, inputData, walked)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    if not hrp or not humanoid then
        setResult(player, "ClimbFailed:NoBody")
        return
    end
    if type(inputData) ~= "table" or (inputData.name == nil and inputData.position == nil) then
        setResult(player, "ClimbFailed:MissingTarget")
        return
    end
    local part
    if inputData.name ~= nil then
        part = findNamed(inputData.name)
        if not part then
            setResult(player, "ClimbFailed:NoSuchName:" .. tostring(inputData.name))
            return
        end
    else
        local pos = parsePosition(inputData.position)
        if not pos then
            setResult(player, "ClimbFailed:InvalidPosition")
            return
        end
        local params = RaycastParams.new()
        params.FilterType = Enum.RaycastFilterType.Exclude
        params.FilterDescendantsInstances = { player.Character, heldBlocksByPlayer[player] }
        local hit = Workspace:Raycast(pos + Vector3.new(0, 3, 0), Vector3.new(0, -8, 0), params)
        part = hit and hit.Instance or nil
        if not part or part.Name == "Lawn" or part.Name == "Meadow" then
            setResult(player, "ClimbFailed:NothingThere")
            return
        end
    end
    if heldBlocksByPlayer[player] == part then
        setResult(player, "ClimbFailed:Holding")
        return
    end
    local parts = partsOfNamed(part)
    local b = boundsOf(parts)
    if part.Name == "House" or part.Name == "HouseRoof_1" or part.Name == "HouseRoof_2" then
        -- 軒の側（x の端）から上がる
        b = { minX = b.minX, maxX = b.maxX, minY = b.minY, maxY = b.maxY, minZ = HOUSE.front + 0.2, maxZ = HOUSE.z + 5.6 * HOUSE.K - 0.2 }
    end
    local p = hrp.Position
    local feetY = p.Y - FEET_OFFSET
    local nx, nz, ox, oz, dist = nearestEdge(b, p)
    if part.Name == "House" or part.Name == "HouseRoof_1" or part.Name == "HouseRoof_2" then
        local side = (p.X >= HOUSE.x) and 1 or -1
        nx, nz = side > 0 and b.maxX or b.minX, clampValue(p.Z, b.minZ, b.maxZ)
        ox, oz = side, 0
        dist = math.abs(p.X - nx)
    end
    local inside = p.X > b.minX and p.X < b.maxX and p.Z > b.minZ and p.Z < b.maxZ
    local inset = tonumber(inputData._inset) or CLIMB_INSET -- _inset / _delay は確かめ用
    local tx, tz = nx - ox * inset, nz - oz * inset
    local topY = surfaceY(parts, tx, tz, b.maxY + 2)
    if not topY then
        setResult(player, "ClimbFailed:NoTop")
        return
    end
    if inside and math.abs(feetY - topY) < 0.4 then
        setResult(player, "ClimbDone:AlreadyOn")
        return
    end
    local rise = topY - feetY
    if rise < 0.3 then
        setResult(player, "ClimbFailed:NotHigher:" .. round1(rise))
        return
    end
    local onHouse = part.Name == "House" or part.Name == "HouseRoof_1" or part.Name == "HouseRoof_2"
    local maxRise = CLIMB_MAX_RISE + (onHouse and CLIMB_HOUSE_EXTRA or 0)
    if rise > maxRise + 0.05 then
        setResult(player, "ClimbFailed:TooHigh:" .. round1(rise))
        return
    end
    if dist > CLIMB_NEAR then
        if walked then
            setResult(player, "ClimbFailed:CannotReach")
            return
        end
        local goal = Vector3.new(nx + ox * (PATH_BODY_RADIUS + 0.35), p.Y, nz + oz * (PATH_BODY_RADIUS + 0.35))
        walkThen(player, "Climb", goal, function() climbOnto(player, inputData, true) end)
        return
    end
    -- 物の方を向いて跳び、少し遅れて上の面へ歩く
    cancelPath(player)
    humanoid:CancelMoveTo()
    hrp.CFrame = CFrame.lookAt(p, p + Vector3.new(-ox, 0, -oz))
    lastJumpAt[player] = os.clock()
    humanoid.JumpPower = CLIMB_JUMP_POWER
    if onHouse then
        -- よじ登る分だけ強く跳ぶ。跳び終わったら、ふだんの強さへ戻す（あとの登りの途中で戻さないよう、自分の番号のときだけ）
        local mine = {}
        snowHooks.houseJump = mine
        humanoid.JumpPower = CLIMB_JUMP_POWER * math.sqrt((maxRise + CLIMB_HOUSE_SPARE) / CLIMB_MAX_RISE)
        task.delay(0.4, function()
            if snowHooks.houseJump == mine then pcall(function() humanoid.JumpPower = CLIMB_JUMP_POWER end) end
        end)
    end
    humanoid.Jump = true
    local top = Vector3.new(tx, topY, tz)
    local st = { parts = parts, top = top, topY = topY, back = p, startFeet = feetY, at = os.clock(), rise = rise, bounds = b, name = part.Name }
    climbing[player] = st
    -- 跳んで約 0.06 秒後に上の面へ歩き出す（木箱・家の軒で確かめた値。遅らせると縁に当たって届かない）
    local delay = tonumber(inputData._delay) or (onHouse and CLIMB_HOUSE_DELAY or CLIMB_JUMP_DELAY)
    task.delay(delay, function()
        if climbing[player] == st then
            -- 体の MoveTo は 0.5 手前で止まるので、内側へ少し先を指す
            humanoid:MoveTo(Vector3.new(tx - ox * MOVE_TO_STOP_SHORT, topY + FEET_OFFSET, tz - oz * MOVE_TO_STOP_SHORT))
        end
    end)
    setResult(player, "ClimbStarted")
end

-- 待つ（Wait）。投げたあとに様子を見る、など
local function startWait(player, inputData)
    local seconds = type(inputData) == "table" and tonumber(inputData.seconds) or nil
    if not seconds or seconds ~= seconds or seconds < 0 then
        seconds = 1
    end
    local token = {}
    waits[player] = token
    setResult(player, "WaitStarted")
    task.delay(seconds, function()
        if waits[player] == token then
            waits[player] = nil
            setResult(player, "WaitDone")
        end
    end)
end

-- 頼まれた途中の行動（歩いてから拾う・登る・待つ）を取りやめる。新しい行動が来たときに呼ぶ
local function cancelPending(player)
    local state = activePaths[player]
    if state and state.onArrive then
        activePaths[player] = nil
        local humanoid = getHumanoid(player)
        if humanoid then humanoid:CancelMoveTo() end
    end
    climbing[player] = nil
    waits[player] = nil
    jumpMoves[player] = nil
    if fruitHooks.cancel then
        fruitHooks.cancel(player)
    end
end

RunService.Heartbeat:Connect(function()
    local now = os.clock()
    for player, st in pairs(climbing) do
        local hrp = getHumanoidRootPart(player)
        local humanoid = getHumanoid(player)
        if not hrp or not humanoid then
            climbing[player] = nil
        else
            local p = hrp.Position
            local feet = p.Y - FEET_OFFSET
            local t = now - st.at
            -- 上の面の高さで落ち着いたら登れた（隣の同じ高さの物に乗ったときも、登れたことにする）
            if t > 0.35 and feet >= st.topY - 0.35 and math.abs(hrp.AssemblyLinearVelocity.Y) < 1.5 then
                climbing[player] = nil
                setResult(player, "ClimbDone")
            elseif t > CLIMB_TIMEOUT or (t > 0.7 and feet < st.startFeet + 0.2 and math.abs(hrp.AssemblyLinearVelocity.Y) < 1.5) then
                -- 届かなかった: 壁際に張り付いたままにせず、跳ぶ前の所へ戻る
                climbing[player] = nil
                humanoid:MoveTo(st.back)
                setResult(player, "ClimbFailed:Missed:" .. round1(st.rise))
            end
        end
    end
    for player, jm in pairs(jumpMoves) do
        local hrp = getHumanoidRootPart(player)
        if not hrp then
            jumpMoves[player] = nil
        else
            local d = math.sqrt((jm.target.X - hrp.Position.X) ^ 2 + (jm.target.Z - hrp.Position.Z) ^ 2)
            if d < 0.7 or now - jm.at > 1.5 then
                jumpMoves[player] = nil
                if player:GetAttribute("LastActionResult") == "MoveToStarted:Jump" then
                    setResult(player, d < 1.2 and "MoveToReached" or ("MoveToReached:Short:" .. string.format("%.1f", d)))
                end
            end
        end
    end
end)

-- まとめて送る行動（Actions）: {"actions": [{"do": "Pickup", "name": "Block_3"}, {"do": "Place", "on": "Block_2"}, ...]}
-- 前の手が終わってから次へ進む。途中で失敗したらそこで止め、何手目の何がどういう理由で止まったかと、残りの並びを返す。
-- 動いている間は体の属性 ActionsRunning = true。終わったら（止まったときも）recent_events に "ActionsDone" を出し、
-- 同じ中身を体の属性 ActionsReport（JSON）にも残す
local HttpService = game:GetService("HttpService")
local ReplicatedStorage = game:GetService("ReplicatedStorage")
local actionsEvent = Instance.new("RemoteEvent")
actionsEvent.Name = "ActionsDone"
pcall(function() actionsEvent.Parent = ReplicatedStorage end)

local actionRuns = {} -- player -> { id, steps, index, results, cur }
local actionRunCounter = 0
local ACTION_STEP_TIMEOUT = 180 -- 一手がこれより長く終わらなければ止める（道を歩く・登るなどはそれぞれ先に終わる）

local function isInProgress(code)
    return type(code) == "string" and (string.find(code, "Started", 1, true) ~= nil or string.sub(code, -7) == "Walking")
end

local function isFailure(code)
    return type(code) ~= "string" or string.find(code, "Failed", 1, true) ~= nil
        or string.sub(code, 1, 11) == "RollStopped" or code == "InvalidAction" or string.sub(code, 1, 14) == "ResetAfterFall"
        or code == "BodyReturned"
end

local function stepVerb(step)
    return type(step) == "table" and tostring(step["do"] or "?") or "?"
end

local actionsSummary = nil -- まとめて送る行動の日本語の一文（「結果の日本語の文」の節で中身を入れる）

local function finishRun(player, run, failIndex, failCode, failText, remainFrom)
    if actionRuns[player] == run then
        actionRuns[player] = nil
    end
    local remaining = {}
    for i = remainFrom, #run.steps do
        table.insert(remaining, run.steps[i])
    end
    -- 空の並びは JSON で {} になってしまうので、空のときは results / remaining を載せない（無ければ 0 手）
    local payload = {
        id = run.id,
        ok = failIndex == nil,
        total = #run.steps,
        completed = #run.results,
        results = #run.results > 0 and run.results or nil,
        remaining = #remaining > 0 and remaining or nil,
    }
    if failIndex then
        payload.failed = { index = failIndex, ["do"] = stepVerb(run.steps[failIndex]), result = failCode, text = failText }
    end
    local code
    if failIndex then
        code = "ActionsStopped:" .. failIndex .. ":" .. tostring(failCode)
    else
        code = "ActionsDone:" .. #run.steps
    end
    payload.code = code
    payload.text = actionsSummary and actionsSummary(payload) or nil
    player:SetAttribute("ActionsRunning", false)
    player:SetAttribute("ActionsId", run.id)
    local okJson, json = pcall(function() return HttpService:JSONEncode(payload) end)
    if okJson then
        player:SetAttribute("ActionsReport", json)
    end
    pcall(function() actionsEvent:FireClient(player, payload) end)
    setResult(player, code, payload.text)
end

local function advanceRun(player, run)
    run.index = run.index + 1
    local i = run.index
    if i > #run.steps then
        finishRun(player, run, nil, nil, nil, #run.steps + 1)
        return
    end
    local step = run.steps[i]
    local verb = type(step) == "table" and step["do"] or nil
    if type(verb) ~= "string" or verb == "" then
        finishRun(player, run, i, "ActionsFailed:BadStep", nil, i + 1)
        return
    end
    if verb == "Actions" then
        finishRun(player, run, i, "ActionsFailed:Nested", nil, i + 1)
        return
    end
    local data = {}
    for k, v in pairs(step) do
        if k ~= "do" then data[k] = v end
    end
    -- 待つ手は、待つ秒数より長く待ってから止める（長い Wait を道具の不具合と取り違えないように）
    local limit = ACTION_STEP_TIMEOUT
    if verb == "Wait" and tonumber(data.seconds) then
        limit = math.max(ACTION_STEP_TIMEOUT, tonumber(data.seconds) + 30)
    end
    run.cur = { seq = resultSeq[player] or 0, at = os.clock(), verb = verb, block = heldBlocksByPlayer[player], limit = limit }
    handleInput(player, verb, data)
end

local function startRun(player, inputData)
    local steps = type(inputData) == "table" and inputData.actions or nil
    if type(steps) ~= "table" then
        setResult(player, "ActionsFailed:MissingActions")
        return
    end
    actionRunCounter = actionRunCounter + 1
    local run = { id = actionRunCounter, steps = steps, index = 0, results = {} }
    actionRuns[player] = run
    player:SetAttribute("ActionsRunning", true)
    player:SetAttribute("ActionsId", run.id)
    setResult(player, "ActionsStarted:" .. #steps)
    advanceRun(player, run)
end

local function stopRun(player, why)
    local run = actionRuns[player]
    if not run then return end
    actionRuns[player] = nil
    cancelPending(player)
    finishRun(player, run, run.index, why, nil, run.index)
end

local function placingNow(block)
    if not block then return false end
    for _, pb in ipairs(placingBlocks) do
        if pb.block == block then return true end
    end
    return false
end

RunService.Heartbeat:Connect(function()
    local now = os.clock()
    for player, run in pairs(actionRuns) do
        local cur = run.cur
        if cur then
            local seq = resultSeq[player] or 0
            local code = player:GetAttribute("LastActionResult")
            local finished, failed = false, false
            if seq > cur.seq then
                if isInProgress(code) then
                    if now - cur.at > (cur.limit or ACTION_STEP_TIMEOUT) then
                        finished, failed, code = true, true, "ActionsFailed:StepTimeout"
                    end
                elseif isFailure(code) then
                    finished, failed = true, true
                elseif cur.verb == "Place" and placingNow(cur.block) then
                    -- 置き終わる（0.3 秒）まで待つ
                elseif cur.verb == "Jump" and now - cur.at < 0.6 then
                    -- 着地するまで待つ
                else
                    finished = true
                end
            elseif now - cur.at > 0.5 then
                -- 結果を書かない行動（見え方の切り替えなど）
                finished, code = true, "Done"
            end
            if finished then
                run.cur = nil
                local text = player:GetAttribute("LastActionText")
                if failed then
                    finishRun(player, run, run.index, code, text, run.index + 1)
                else
                    table.insert(run.results, { index = run.index, ["do"] = cur.verb, result = code, text = text })
                    advanceRun(player, run)
                end
            end
        end
    end
end)

--------------------------------------------------------------------------------
-- 動かせる物の置き場所を残す（2026-11-06 カノン承認）
--------------------------------------------------------------------------------
-- 庭はリセットしない。積み木・木箱・ボール・岩・岩から生まれた立方体・輪（と、あとで足す柚子の実）の
-- 位置・向き・固定の有無を保存庫（"objects"）に残し、起動し直したら戻す。雪玉・雪だるまは雪の節が "snow" に残す。
-- 前の起動の "objects" は start_garden.py が今の起動へ写す（一度も残したことが無ければ keep_defaults を書く＝初めの並びのまま）。
-- 戻すときは、全部を一度固定して置いてから、少し待って一斉に放す（積んだ塔がそのまま立つように）。
local OBJECTS_SAVE_CHECK = 10 -- 秒。変わっていれば書く
local OBJECTS_RELEASE_DELAY = 0.5
local objectsBroken = false
local objectsLoaded = false -- 戻し終えるまでは書かない（前の起動の分を初めの並びで上書きしないため）
local lastObjectsSig = nil
local objectKinds = {} -- RenderRole -> { create = function(item, pos) -> part, extra = function(part, item), restore = function(part, item) }
local objectsExtra = {} -- 名前 -> { save = function() -> 値, restore = function(値) }（柚子の枝の状態など、物ではない分）
local unknownItems = {} -- 戻し方の分からない物（この版に無い種類）。捨てずにそのまま書き戻す

local function savedObject(part)
    if not part:IsA("Part") then return false end
    if part:GetAttribute("RenderRole") == "YuzuSprout" then return true end
    return part:GetAttribute("IsPickupObject") == true and not snowObjects[part]
        and part:GetAttribute("RenderRole") ~= "Snowball"
end

local function r4(v)
    return math.floor(v * 10000 + 0.5) / 10000
end

objectKinds.PickupObject = {
    create = function(item, pos) return createBlock(item.name, pos, item.color or "Pink") end,
}
objectKinds.Rock = {
    create = function(item, pos)
        local size = item.size and Vector3.new(item.size[1], item.size[2], item.size[3]) or ROCK_SIZE
        local r = createRock(item.name, pos, size)
        armRockImpact(r)
        return r
    end,
}
objectKinds.Ball = {
    create = function(item, pos) return createBall(item.name, pos) end,
}
objectKinds.Crate = {
    create = function(item, pos)
        local size = item.size and item.size[1] or 1.5
        return createCrate(item.name, size, pos, tonumber(item.density) or 1000)
    end,
    extra = function(part, item)
        item.density = r4(part:GetMass() / math.max(0.001, part.Size.X * part.Size.Y * part.Size.Z))
    end,
}
objectKinds.Ring = {
    create = function(item, pos)
        local size = item.size and Vector3.new(item.size[1], item.size[2], item.size[3]) or Vector3.new(3.6, 0.56, 3.6)
        return createRing(item.name, pos, item.color or "Yellow", nil, size)
    end,
}

-- 持っている物は体の前の地面に、置いている途中の物は置き終わる所に、それ以外は今の所に残す
local function savedCFrame(part)
    for player, hb in pairs(heldBlocksByPlayer) do
        if hb == part then
            local hrp = getHumanoidRootPart(player)
            if hrp then
                local f = hrp.CFrame.LookVector
                local q = Vector3.new(hrp.Position.X, hrp.Position.Y - FEET_OFFSET + part.Size.Y / 2 + 0.02, hrp.Position.Z)
                    + Vector3.new(f.X, 0, f.Z) * (PATH_BODY_RADIUS + part.Size.Magnitude / 2 + 0.2)
                return CFrame.new(q), false
            end
        end
    end
    for _, pb in ipairs(placingBlocks) do
        if pb.block == part then
            return pb.targetCFrame, false
        end
    end
    return part.CFrame, part.Anchored
end

local function serializeObjects()
    local items = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if savedObject(part) then
            local cf, anchored = savedCFrame(part)
            local rx, ry, rz = cf:ToOrientation()
            local pos = cf.Position
            local item = {
                name = part.Name,
                kind = part:GetAttribute("RenderRole"),
                color = part:GetAttribute("ItemColorName"),
                size = { r4(part.Size.X), r4(part.Size.Y), r4(part.Size.Z) },
                p = { r4(pos.X), r4(pos.Y), r4(pos.Z) },
                r = { r4(rx), r4(ry), r4(rz) },
                anchored = anchored and true or false,
            }
            local k = objectKinds[item.kind]
            if k and k.extra then
                k.extra(part, item)
            end
            table.insert(items, item)
        end
    end
    for _, item in ipairs(unknownItems) do
        if not findWorkspaceChild(item.name) then
            table.insert(items, item)
        end
    end
    table.sort(items, function(a, b) return a.name < b.name end)
    return items
end

local function restoreObjects(saved)
    if saved.keep_defaults then
        return nil
    end
    local keep = {}
    local release = {}
    for _, item in ipairs(saved.items or {}) do
        local kind = objectKinds[item.kind]
        local pos = item.p and Vector3.new(tonumber(item.p[1]) or 0, tonumber(item.p[2]) or 1, tonumber(item.p[3]) or 0) or nil
        if not kind and type(item.name) == "string" then
            table.insert(unknownItems, item)
        end
        if kind and pos and type(item.name) == "string" then
            local part = findWorkspaceChild(item.name)
            if not part then
                part = kind.create(item, pos)
            end
            if part then
                keep[part] = true
                local r = item.r or { 0, 0, 0 }
                part.Anchored = true
                part.CFrame = CFrame.new(pos) * CFrame.fromOrientation(tonumber(r[1]) or 0, tonumber(r[2]) or 0, tonumber(r[3]) or 0)
                part.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
                part.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
                if kind.restore then
                    kind.restore(part, item)
                end
                release[part] = item.anchored == true
                local n = tonumber(string.match(item.name, "^ImpactBlock_(%d+)$"))
                if n and n > impactBlockCounter then
                    impactBlockCounter = n
                end
            end
        end
    end
    if type(saved.extra) == "table" then
        for key, ex in pairs(objectsExtra) do
            if saved.extra[key] ~= nil then
                pcall(ex.restore, saved.extra[key])
            end
        end
    end
    -- 残したときに無かった物（初めの並びで作り直された物）は片付ける
    for _, part in ipairs(Workspace:GetChildren()) do
        if savedObject(part) and not keep[part] then
            destroyBlock(part)
        end
    end
    return release
end

-- 戻した物を、少し待ってから一斉に放す
local function releaseRestored(release)
    for part, anchored in pairs(release) do
        if part.Parent then
            local held = false
            for _, hb in pairs(heldBlocksByPlayer) do
                if hb == part then held = true end
            end
            if not held and not placingNow(part) then
                part.Anchored = anchored
                part.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
                part.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
            end
        end
    end
end

task.spawn(function()
    -- 物の種類（柚子の実・芽など）が全部そろってから戻す
    task.wait(1)
    local fastUntil = os.time() + 60
    local saveFailed = false
    while true do
        if not objectsLoaded then
            local ok, saved = pcall(function() return gardenStore:GetAsync("objects") end)
            if ok and type(saved) == "table" then
                local okRestore, err = pcall(restoreObjects, saved)
                -- 試しで起動した庭か（start_garden.py が GARDEN_DEBUG=1 のときだけ "debug" を書く）
                local okDebug, dbg = pcall(function() return gardenStore:GetAsync("debug") end)
                snowHooks.debugEnabled = okDebug and type(dbg) == "table" and dbg.on == true
                if okRestore and type(err) == "table" then
                    task.wait(OBJECTS_RELEASE_DELAY)
                    local okRelease, err2 = pcall(releaseRestored, err)
                    if not okRelease then
                        print("[garden] objects release error: " .. tostring(err2))
                        textHooks.problem("ObjectsReleaseError", tostring(err2))
                    end
                end
                if not okRestore then
                    -- 戻しきれなかったときは、この起動では書かない（前の起動の分を崩れた並びで上書きしないため）
                    print("[garden] objects restore error: " .. tostring(err))
                    textHooks.problem("ObjectsRestoreError", tostring(err))
                    objectsBroken = true
                end
                objectsLoaded = true
            end
        elseif not objectsBroken then
            local items = serializeObjects()
            local extra = {}
            for key, ex in pairs(objectsExtra) do
                local okEx, v = pcall(ex.save)
                if okEx then extra[key] = v end
            end
            local okSig, sig = pcall(function() return HttpService:JSONEncode({ items, extra }) end)
            if okSig and (saveFailed or sig ~= lastObjectsSig) then -- 失敗したあとは、並びが元に戻っていても書き直す
                local okSave = pcall(function()
                    gardenStore:SetAsync("objects", { items = items, extra = extra, saved_at = os.time() })
                end)
                if okSave then
                    lastObjectsSig = sig
                    if saveFailed then print("[garden] objects saved again") end -- 入れる台本（swap_in.py）が、いまは保存できていると分かるように
                    saveFailed = false
                elseif not saveFailed then
                    saveFailed = true -- 続けて失敗している間は、最初の一度だけ書く。次に書けるまで、毎回やり直す
                    print("[garden] objects save error")
                    textHooks.problem("ObjectsSaveError", "物の並びを保存できませんでした")
                end
            end
        end
        if not objectsLoaded and os.time() < fastUntil then
            task.wait(0.5)
        else
            task.wait(objectsLoaded and OBJECTS_SAVE_CHECK or 10)
        end
    end
end)

--------------------------------------------------------------------------------
-- 柚子の実と芽（2026-11-06 カノン承認）
--------------------------------------------------------------------------------
-- 柚子の木（Tree_3 / Tree_4 と、柵の外の Tree_Out_6 / Tree_Out_7）の茂みに、本体の物として実を付ける。
-- 実の位置は renderer が描く茂みの表面から選んだ点（木の形は PropSeed で固定してある。変えると実が浮く）。
-- 木に付いている間は固定（通り抜ける）。投げた物・蹴った物が当たると落ちて、ふつうの物になる（拾う・投げる・置く・蹴る）。
-- 取れた枝には、本物の日数で FRUIT_REGROW_DAYS たつとまた実が付く。色と数は旭川の暦で変わる:
--   6月 青い実4つ・7月 6つ・8〜11月 8つ（9月から色づき、11月末に黄色）・12〜2月 黄色6つ・3〜5月 実なし（木に付いた分は無くなる）
-- 手が届くのは足もと +5.0 まで、跳べば +6.8 まで（跳ぶ高さ +1.82 の実測）。高い枝の実は、当てるか登るかしないと取れない。
-- 落ちた実・取った実は、木に付いていない限り消さない（季節が変わっても、庭に残る）。
--
-- 落ちた実が芝生か野原の上で止まってから、本物の日数で SPROUT_DAYS たつと、その場で芽が出る（止まった日時を実に残す。
-- 庭が止まっていた間も日数は進む）。その時に花が雪に隠れる積雪があれば、雪が消えるまで待つ。木や芽のそばでは実のまま残す。
-- 芽は本物の日数で育ち、SPROUT_STAGES の最後で小さな柚子の木になって、実を付ける。庭が止まっていた間も育つ。
-- この芽の決まりは柚月への説明には書かない（Description にも書かない）。
-- 一番外側の local が多く（Luau は一つの関数に 200 まで）、この節は関数の中に包んで別の枠で動かす
;(function()
local FRUIT_SIZE = 0.4
local FRUIT_DENSITY = 0.9
local FRUIT_HAND_REACH = 5.0
local FRUIT_JUMP_GAIN = 1.82
local FRUIT_REACH_XZ = 1.6 -- 体の中心から実の真下までがこれ以内なら手が届く
local FRUIT_REGROW_DAYS = 4
local FRUIT_HIT_SPEED = 1.5 -- これより速く動いている物が当たると落ちる
local FRUIT_CHECK_SECONDS = 30
local FRUIT_GREEN = Color3.fromRGB(116, 172, 64)
local FRUIT_YELLOW = Color3.fromRGB(255, 214, 64)
local SPROUT_DAYS = 10
local SPROUT_SPACING = 3.5
local SPROUT_CHECK_SECONDS = 10
local SPROUT_STAGES = { -- { 芽が出てからの日数, 段階, 高さ, 茂みの半径（無ければ 0）, 当たり判定 }
    { 0, "sprout", 0.35, 0, false },
    { 20, "seedling", 0.9, 0, false },
    { 90, "sapling", 1.8, 0.55, true },
    { 240, "young", 3.0, 0.95, true },
    { 540, "tree", 4.0, 1.5, true },
}
local GROWN_TREE_SLOTS = 4

local YUZU_SLOTS = {
    Tree_3 = { { -16.81, 4.83, 1.76 }, { -14.19, 4.87, 6.02 }, { -18.14, 5.73, 5.31 }, { -13.51, 5.98, 3.71 }, { -15.93, 6.32, 5.85 }, { -14.8, 5.76, 2.02 }, { -17.25, 7.21, 2.83 }, { -14.62, 7.11, 5.25 } },
    Tree_4 = { { 14.21, 4.79, 7.2 }, { 15.35, 4.93, 2.65 }, { 11.62, 5.94, 4.22 }, { 16.15, 6.54, 5.41 }, { 13.71, 6.41, 3.05 }, { 13.1, 6.27, 5.86 }, { 12.44, 7.28, 4.76 }, { 13.67, 7.25, 6.3 } },
    Tree_Out_6 = { { -35.74, 4.86, 13.26 }, { -39.84, 4.89, 12.73 }, { -38.5, 6.21, 17.03 }, { -39.73, 6.54, 14.71 }, { -36.67, 6.21, 15.29 }, { -37.78, 6.26, 12.48 }, { -39.57, 6.97, 12.97 }, { -38.5, 7.18, 16.32 } },
    Tree_Out_7 = { { 37.55, 4.83, 16.17 }, { 33.51, 4.84, 18.58 }, { 37.51, 6.21, 20.57 }, { 35.03, 6.33, 16.72 }, { 35.11, 6.37, 19.73 }, { 37.57, 6.45, 18.12 }, { 36.47, 7.06, 16.7 }, { 36.24, 6.96, 20.47 } },
}
local TREE_PROP_SEEDS = { Tree_1 = "67", Tree_2 = "68", Tree_3 = "69", Tree_4 = "70", Tree_Out_1 = "71", Tree_Out_2 = "72", Tree_Out_3 = "73", Tree_Out_4 = "74", Tree_Out_5 = "75", Tree_Out_6 = "76", Tree_Out_7 = "77" }

local fruitsOnTree = {} -- "木の名前:番号" -> 実
local fruitPicked = {} -- "木の名前:番号" -> 取れた時刻（os.time）
local fruitRest = {} -- 落ちた実 -> { pos, since }（地面で止まった日時。動かされたら新しく止まった日時に書き換える）
local fruitJumps = {} -- player -> { block, at, take }（跳んで実に手を伸ばしている）
local sprouts = {} -- 芽 -> true
local yuzuCounter = 0
local sproutCounter = 0
local fruitReady = false -- 置き場所を戻し終えてから木に実を付ける

for name, seed in pairs(TREE_PROP_SEEDS) do
    local tree = findWorkspaceChild(name)
    if tree then
        tree:SetAttribute("PropSeed", seed)
    end
end

local function jstDate()
    return os.date("!*t", os.time() + JST_OFFSET)
end

-- 今の季節の、木一本あたりの実の数と色づき（0 青い〜1 黄色）
local function fruitSeason()
    local d = jstDate()
    local m = d.month
    if m >= 3 and m <= 5 then
        return 0, 0
    end
    local count = (m == 6 and 4) or (m == 7 and 6) or ((m >= 8 and m <= 11) and 8) or 6
    local ripe
    if m == 12 or m <= 2 then
        ripe = 1
    elseif m <= 8 then
        ripe = 0
    else
        ripe = clampValue(((m - 9) * 30.5 + d.day - 1) / 91, 0, 1)
    end
    return count, ripe
end

-- 柚子の花（2026-11-22 カノン「花を足す」）。実と同じく庭の場所の暦で決まる:
--   5月8日〜17日 つぼみ（1）・5月18日〜31日 花（2）・ほかの日は 0。6月1日からは青い実が付く（花のあとに実）。
-- 木の属性 Blossom に載せる。絵は renderer が茂みに白い花を描き、木の説明（Description）と家の窓の文も同じ値から作る。
-- 花の時期は、柚月への説明に先には書かない（付いている間だけ、木の説明と窓の文に出る）。
-- 確かめ用: DebugFruit {blossom = 0〜2} で段階を決め打ちにする（{blossom = -1} で暦に戻す）
fruitHooks.blossomStage = function()
    if fruitHooks.blossomDebug then
        return fruitHooks.blossomDebug
    end
    local d = jstDate()
    if d.month ~= 5 or d.day < 8 then
        return 0
    end
    return d.day < 18 and 1 or 2
end
-- 花の咲いている木が庭にあるか（家の窓の文が使う）。暦を引き直さず、木に載っている値を見る
-- （木の説明・絵と同じ出どころ。起動したての、まだ木に載せる前に、窓だけ先に「咲いている」と書かないため。Codex 1 巡目）
-- 木の一年（2026-11-22 カノン「もう1年分作っちゃおう」）。庭の場所の暦で、柚子ではない庭の木と、遠くの林の姿が替わる:
--   0 葉が無い（11月8日〜4月30日）・1 芽吹き（5月1日〜）・2 新緑（5月15日〜）・3 夏の緑（6月15日〜）・
--   4 色づき始め（9月25日〜）・5 紅葉（10月10日〜）・6 散り（10月25日〜11月7日）
-- LEAF_CALENDAR は、段階 1〜6 と、0 に戻る日（年の何日目か。うるう年でない年で数える）。
-- 庭の木は、木ごとに数日ずらす（PropSeed から決まる -3〜+3 日）。段階は木の属性 Leaf に載せる（絵と説明が同じ値を見る）。
-- 遠くの林は絵の側が塗る: GardenSky の属性 SeasonDay（今日が年の何日目か）と LeafCalendar（この表）を見る。
-- 柚子の木は冬も葉が落ちない（Leaf は付けない）。
-- 紅葉の色は木ごとに 1 つ（PropSeed から決まる 0〜4。属性 LeafTone。絵の側の色の表 LEAF_AUTUMN と同じ並び:
--   0 赤・1 だいだい・2 黄・3 赤・4 黄）。
-- 柚月に出るのは、木の説明（夏のほかは「いまは、…」の一文が付く）と、家の窓の文（一年中。夜以外）。
-- 木の一年の時期は、柚月への説明に先には書かない（その姿の間だけ、木の説明と窓の文に出る）。
-- 確かめ用: DebugFruit {day = 1〜366} で日を決め打ちにする（{day = -1} で暦に戻す）
fruitHooks.LEAF_CALENDAR = { 121, 135, 166, 268, 283, 298, 312 }
fruitHooks.seasonDay = function()
    if fruitHooks.seasonDebug then
        return fruitHooks.seasonDebug
    end
    return jstDate().yday
end
fruitHooks.leafStage = function(shift)
    local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1
    local n = 0
    for _, start in ipairs(fruitHooks.LEAF_CALENDAR) do
        if d >= start then n = n + 1 end
    end
    return n >= #fruitHooks.LEAF_CALENDAR and 0 or n
end
-- 桜（2026-11-22）。柵の中の 1 本（Tree_2。秋は赤く色づく木）が、春に桜の花を咲かせる。同じ暦で:
--   1 つぼみ（4月28日〜）・2 花（5月3日〜）・3 散り（5月10日〜）・4 木の下に花びらが残る（5月14日〜17日）・ほかの日は 0
-- 木の属性 Sakura に載せる。つぼみと花の間は葉を出さず（Leaf を 0 に）、散りの間は芽吹き（Leaf を 1 に）にする。
-- 柚月に出るのは、木の説明の一文（つぼみ・花・散りの間）と、家の窓の文（花と散りの間の、夜以外）。
-- この木が桜だということも、咲く時期も、柚月への説明に先には書かない（つぼみが付いた日に、初めて分かる）
fruitHooks.SAKURA_TREE = "Tree_2"
fruitHooks.SAKURA_CALENDAR = { 118, 123, 130, 134, 138 }
-- shift は日数のずれ（-1 なら昨日の段階。家の窓の文が「その段階になって何日目か」を数えるのに使う）
fruitHooks.sakuraStage = function(shift)
    local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1
    local n = 0
    for _, start in ipairs(fruitHooks.SAKURA_CALENDAR) do
        if d >= start then n = n + 1 end
    end
    return n >= #fruitHooks.SAKURA_CALENDAR and 0 or n
end
-- 暦で決まる姿が、いまの姿になって何日目か（0 ならその日に替わった）。at(ずれの日数) がその日の姿を返す。
-- 家の窓の文が「替わったところ（顕著な変化）」と「続いている姿」を分けるのに使う。暦だけから決まる（同じ日なら同じ答え）
fruitHooks.stageAge = function(at)
    local now = at(0)
    for k = 1, 40 do
        if at(-k) ~= now then return k - 1 end
    end
    return 40
end
-- 替わってから何日目までを「替わったところ」として窓に書くか（0 日目と 1 日目）
fruitHooks.WINDOW_NEW_DAYS = 1
-- 芝と野原の一年（2026-11-22）。同じ暦で、芝生・野原・遠くの丘の草の色が替わる（塗るのは絵の側）:
--   0 枯れ色（11月8日〜4月15日）→ 1 若草（5月15日）→ 2 今までの緑（6月9日）→ 3 夏の深い緑（7月15日〜9月1日）
--   → 4 黄ばんだ緑（10月1日）→ 5 枯れ色（11月8日。0 と同じ色）。間の日は、隣どうしの間の値（少しずつ替わる）
-- GRASS_CALENDAR は { 年の何日目か, その日の値 } の並び。GardenSky の属性 GrassTone に載せる（小数 2 桁）。
-- 柚月に出るのは、芝生と野原の説明の一文（夏の緑の間と、雪に隠れている間は付かない）と、
-- 家の窓の文（春に緑が出てくる間の、夜以外）。時期は、柚月への説明に先には書かない
fruitHooks.GRASS_CALENDAR = { { 105, 0 }, { 135, 1 }, { 160, 2 }, { 196, 3 }, { 244, 3 }, { 274, 4 }, { 312, 5 } }
fruitHooks.grassTone = function(shift)
    local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1
    local cal = fruitHooks.GRASS_CALENDAR
    for i = 2, #cal do
        local a, b = cal[i - 1], cal[i]
        if d >= a[1] and d < b[1] then
            return math.floor((a[2] + (b[2] - a[2]) * (d - a[1]) / (b[1] - a[1])) * 100 + 0.5) / 100
        end
    end
    return 0 -- 表の外（11月8日〜4月14日）は枯れ色
end
-- いまの草の様子（空に載っている値を見る。絵と同じ出どころ）。
--   "dry" 枯れ色・"sprout" 枯れ色の間から緑・"young" 若草・"yellow" 黄ばみ・nil 夏の緑／雪に隠れている／まだ分からない
-- 草の色の値 t から、姿の名前（下の grassLook と、家の窓の文の「何日目か」の数え方が使う）
fruitHooks.grassLookOf = function(t)
    if t < 0.15 or t >= 4.6 then
        return "dry"
    elseif t < 0.85 then
        return "sprout"
    elseif t < 1.6 then
        return "young"
    elseif t >= 3.3 then
        return "yellow"
    end
    return "green"
end
fruitHooks.grassLook = function()
    local t = skyNow and tonumber(skyNow.GrassTone)
    -- 雪に隠れているかは、花壇の文と同じ FlowersHidden で見る（丸めた SnowCover で比べると、絵と境目が少しずれる。Codex 3 巡目）
    if not t or skyNow.FlowersHidden == true then
        return nil
    end
    if t < 0.15 or t >= 4.6 then
        return "dry"
    elseif t < 0.85 then
        return "sprout"
    elseif t < 1.6 then
        return "young"
    elseif t >= 3.3 then
        return "yellow"
    end
    return nil
end
-- 芝生・野原の説明に付ける一文（noun は「芝」か「草」）
fruitHooks.grassText = function(noun)
    local look = fruitHooks.grassLook()
    if look == "dry" then
        return "いまは、" .. noun .. "が枯れ色をしている。春に、また緑になる。"
    elseif look == "sprout" then
        return "いまは、枯れ色の間から、新しい緑が出てきている。"
    elseif look == "young" then
        return "いまは、" .. noun .. "が明るい若草色をしている。"
    elseif look == "yellow" then
        return "いまは、" .. noun .. "が少し黄色くなってきている。"
    end
    return ""
end
-- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。雪に隠れている間・まだ分からないときは nil。
-- 芝生と柵の外の野原は同じ草の色なので、一つの文にする（2026-12-22 カノン: 夏の緑の芝・野原の草の色も書く）。
-- 緑の芽が出てきたその日と次の日は「替わったところ」、そのあとは庭全体の様子。
-- 芽の文（"sprout"）は、草の色の値が枯れ色と若草の間にあるときだけ（絵の芝にも緑がまじって見える間）。
-- frost … 霜の降りた芝生と野原のことを一つの文にするときの形（textHooks.window が霜の文の代わりに使う）。
-- look … 草の姿の名前（庭の木の文とつなぐかを決めるのに使う）
fruitHooks.grassWindow = function()
    local t = skyNow and tonumber(skyNow.GrassTone)
    if not t or skyNow.FlowersHidden == true then return nil end
    local look = fruitHooks.grassLookOf(t)
    local F = textHooks.fact
    local both = "芝生も柵の外の野原も"
    local f
    if look == "sprout" then
        local age = fruitHooks.stageAge(function(k) return fruitHooks.grassLookOf(fruitHooks.grassTone(k)) end)
        -- 2026-12-22 カノン「枯れた芝の間から緑の芽が出ている。」
        if age <= fruitHooks.WINDOW_NEW_DAYS then
            f = F(2, "lawn", "", "枯れた芝や野原の草の間から緑の芽が出始めた", "枯れた芝や野原の草の間から緑の芽が出始め")
            f.frost = "霜の降りた枯れ芝や野原の草の間から緑の芽が出始めた"
        else
            f = F(3, "lawn", "", "枯れた芝や野原の草の間から緑の芽が出ている", "枯れた芝や野原の草の間から緑の芽が出ていて")
            f.frost = "霜の降りた枯れ芝や野原の草の間から緑の芽が出ている"
        end
    elseif look == "young" then
        f = F(3, "lawn", both, "明るい若草色をしている", "明るい若草色をし")
        f.frost = "明るい若草色の芝生にも野原にも霜が降りている"
    elseif look == "green" then
        -- 夏の緑（2026-12-22 カノン: 見慣れた景色も書く）
        f = F(3, "lawn", both, "一面の緑に覆われている", "一面の緑に覆われ")
        f.frost = "緑の芝生にも野原にも霜が降りている"
    elseif look == "yellow" then
        f = F(3, "lawn", both, "少し黄色くなってきている", "少し黄色くなってきていて")
        f.frost = "少し黄色くなってきた芝生にも野原にも霜が降りている"
    else
        f = F(3, "lawn", both, "枯れ色をしている", "枯れ色をし")
        f.frost = "枯れ色の芝生にも野原にも霜が降りている"
    end
    f.look = look
    return f
end
-- 丘の畑と山の雪（2026-11-23 カノン「うん」）。同じ暦で、野原の外の丘の畑の姿と、遠くの山並みの雪が替わる（塗るのは絵の側）。
-- 丘の畑: 林の切れ目の丘に、帯の形の畑が並んでいる（場所と、どの帯に何を植えるかは、絵の側が名前から決める）。
--   作物ごとに、その日の姿を決める。HILL_CALENDAR は { 作物, { 年の何日目か, その日からの姿 }, … }。
--   表のいちばん早い日より前は、いちばん後ろの姿（年をまたいで続く）。
--     wheat（秋まきの麦）: green 4月15日 → turning 7月5日 → gold 7月15日 → stubble 8月1日 → soil 8月25日 → sprout 9月20日（冬を越す）
--     wheat2（春まきの麦）: green 5月15日 → turning 7月10日 → gold 7月20日 → stubble 8月10日 → mustard 9月12日（刈り跡にまいた黄色い花）→ soil 10月10日
--     potato（じゃがいも）: green 5月25日 → flower 6月28日 → green 7月15日 → wither 8月15日 → soil 9月10日
--     beet（ビート）: green 5月15日 → soil 10月25日
--     soba（そば）: green 6月15日 → flower 7月25日 → red 8月21日 → soil 9月20日
--     lavender（ラベンダー）: flower 7月5日 → rest 8月5日
--   GardenSky の属性 HillFields に "wheat:gold,wheat2:turning,…" の形で載せる。
-- 山の雪: 東から南の遠くの山並み（絵の側が描く）の、雪の下りている度合い（0 無い 〜 1 すそまで白い）。
--   （wheat2 の mustard は、刈り跡にまいたキカラシ。beet が soil の間は、ほとんどの帯が土の色）
--   MOUNTAIN_CALENDAR は { 年の何日目か, その日の値 } の並び（間の日は、隣どうしの間の値）:
--     1 すそまで（11月30日〜4月15日）→ 0.62（6月1日）→ 0.3（7月1日）→ 0.08（7月25日）→ 0（8月5日〜9月24日）
--     → 0.2（9月25日。一晩で頂が白くなる）→ 0.45（10月15日）→ 0.9（11月8日）→ 1（11月30日）
--   GardenSky の属性 MountainSnow に載せる（小数 2 桁）。
-- 遠くが見えるか（GardenSky の属性 FarSeen。絵の側の霧・山のかすみと同じ区切り）:
--   "all" 山並みも丘も見える（晴れ）・"hills" 丘だけ（曇り）・"none" 見えない（雨・雪・霧・夜）
-- 柚月に出るのは、野原の説明に付く文（見えている間だけ）と、家の窓の文（花・金色の麦の間と、山の頂が白くなって間もない間。夜以外）。
-- 何がいつ替わるかは、柚月への説明に先には書かない（その姿の間だけ、野原の説明と窓の文に出る）。
-- 確かめ用: DebugFruit {day = 1〜366}（木の一年と同じ口）
fruitHooks.HILL_CALENDAR = {
    { "wheat", { 105, "green" }, { 186, "turning" }, { 196, "gold" }, { 213, "stubble" }, { 237, "soil" }, { 263, "sprout" } },
    { "wheat2", { 135, "green" }, { 191, "turning" }, { 201, "gold" }, { 222, "stubble" }, { 255, "mustard" }, { 283, "soil" } },
    { "potato", { 145, "green" }, { 179, "flower" }, { 196, "green" }, { 227, "wither" }, { 253, "soil" } },
    { "beet", { 135, "green" }, { 298, "soil" } },
    { "soba", { 166, "green" }, { 206, "flower" }, { 233, "red" }, { 263, "soil" } },
    { "lavender", { 186, "flower" }, { 217, "rest" } },
}
fruitHooks.hillFields = function()
    local d = (fruitHooks.seasonDay() - 1) % 365 + 1
    local parts = {}
    for _, crop in ipairs(fruitHooks.HILL_CALENDAR) do
        local stage = crop[#crop][2]
        for i = 2, #crop do
            if d >= crop[i][1] then stage = crop[i][2] end
        end
        table.insert(parts, crop[1] .. ":" .. stage)
    end
    return table.concat(parts, ",")
end
fruitHooks.MOUNTAIN_CALENDAR = {
    { 1, 1 }, { 105, 1 }, { 152, 0.62 }, { 182, 0.3 }, { 206, 0.08 }, { 217, 0 },
    { 267, 0 }, { 268, 0.2 }, { 288, 0.45 }, { 312, 0.9 }, { 334, 1 }, { 366, 1 },
}
fruitHooks.MOUNTAIN_FIRST_SNOW = 268 -- 頂が白くなる日（9月25日）。この日から、雪は下りていく（それより前の年の内は、解けていく）
fruitHooks.mountainSnow = function()
    local d = (fruitHooks.seasonDay() - 1) % 365 + 1
    local cal = fruitHooks.MOUNTAIN_CALENDAR
    for i = 2, #cal do
        local a, b = cal[i - 1], cal[i]
        if d >= a[1] and d < b[1] then
            return math.floor((a[2] + (b[2] - a[2]) * (d - a[1]) / (b[1] - a[1])) * 100 + 0.5) / 100
        end
    end
    return 1
end
-- 遠くが見えるか（w は天気。分からないときは晴れとして描かれるので、晴れと同じ）
fruitHooks.farSeen = function(w, dayPhase)
    if dayPhase == "night" then
        return "none"
    end
    local key = (w and w.key) or "clear"
    if key == "clear" then
        return "all"
    elseif key == "cloudy" then
        return "hills"
    end
    return "none"
end
-- 丘の畑の、目立つ姿（目立つ順）。{ 作物, 姿, 文, 家の窓にも書くか }
fruitHooks.HILL_PHRASES = {
    { "lavender", "flower", "ラベンダーが紫に咲いている", true },
    { "soba", "flower", "そばの白い花が咲いている", true },
    { "potato", "flower", "じゃがいもの白い花が咲いている", true },
    { "wheat", "gold", "麦が金色になっている", true },
    { "wheat2", "gold", "麦が金色になっている", true },
    { "wheat2", "mustard", "黄色い花が一面に咲いている", true },
    { "wheat", "turning", "麦が色づき始めている", false },
    { "wheat2", "turning", "麦が色づき始めている", false },
    { "soba", "red", "そばの畑が赤茶色になっている", false },
    { "wheat", "stubble", "刈り取りの終わった麦の畑が、麦わら色をしている", false },
    { "wheat2", "stubble", "刈り取りの終わった麦の畑が、麦わら色をしている", false },
    { "wheat", "sprout", "秋にまいた麦の芽が、緑の筋になっている", false },
    { "beet", "soil", "土を起こした畑が、茶色く並んでいる", false },
}
-- いま見えている丘の畑の文の並び（空に載っている値を見る。絵と同じ出どころ）。windowOnly なら、家の窓にも書く物だけ。
-- 雪に隠れている・見えない・まだ分からないときは、空の並び
fruitHooks.hillPhrases = function(windowOnly)
    local out = {}
    local text = skyNow and skyNow.HillFields
    if type(text) ~= "string" or skyNow.FlowersHidden == true then
        return out
    end
    if skyNow.FarSeen ~= "all" and skyNow.FarSeen ~= "hills" then
        return out
    end
    local stages = {}
    for crop, stage in string.gmatch(text, "(%w+):(%w+)") do
        stages[crop] = stage
    end
    local said = {}
    for _, p in ipairs(fruitHooks.HILL_PHRASES) do
        if stages[p[1]] == p[2] and (p[4] or not windowOnly) and not said[p[3]] then
            said[p[3]] = true
            table.insert(out, p[3])
        end
    end
    return out
end
-- いま見えている山並みの雪の様子: "none" 雪が無い・"tip" 頂が白い・"left" 高い所に少し残っている・"upper" 上のほうが白い・"full" すそまで白い。
-- 見えない・まだ分からないときは nil
fruitHooks.mountainLook = function()
    local m = skyNow and tonumber(skyNow.MountainSnow)
    if not m or skyNow.FarSeen ~= "all" then
        return nil
    end
    if m < 0.05 then
        return "none" -- 0.05 より下は、絵でも白い所が見えない
    elseif m < 0.3 then
        local d = ((tonumber(skyNow.SeasonDay) or 1) - 1) % 365 + 1
        return d >= fruitHooks.MOUNTAIN_FIRST_SNOW and "tip" or "left"
    elseif m < 0.85 then
        return "upper"
    end
    return "full"
end
-- 野原の説明に付ける文（見えている物だけ。目立つ姿の畑は 2 つまで）
fruitHooks.farText = function()
    local text = ""
    local phrases = fruitHooks.hillPhrases(false)
    if #phrases > 0 then
        text = "野原の向こうの丘の畑では、いま、" .. phrases[1] .. "。"
        if phrases[2] then
            text = text .. phrases[2] .. "。"
        end
    end
    local look = fruitHooks.mountainLook()
    if look then
        text = text .. "東から南にかけての遠くに、山並みが見える。"
        if look == "tip" then
            text = text .. "高い峰の頂が、雪で白い。"
        elseif look == "left" then
            text = text .. "高い所に、雪が少し残っている。"
        elseif look == "upper" then
            text = text .. "上のほうは、雪で白い。"
        elseif look == "full" then
            text = text .. "すそまで、雪で白い。"
        end
    end
    return text
end
-- 家の窓の文の材料: 野原の向こうの林・遠くの丘の畑・遠くの山並み（どれも、遠くが見えている間だけ。2026-12-22 カノン: 季節ごとの姿を全部書く）。
-- 山の頂が白くなったその日と次の日は「替わったところ」、そのあとは庭全体の様子と同じ扱い。
-- 丘の畑の姿: { 作物, 姿, 窓の言い方 }。目立つ順に並べ、同じ言い方は一つにまとめる（畑の名前は、遠くからでも形と色で分かる物だけ）
fruitHooks.HILL_WINDOW = {
    { "lavender", "flower", "紫のラベンダー畑" },
    { "soba", "flower", "白い花の咲いたそば畑" },
    { "potato", "flower", "白い花の咲いたじゃがいも畑" },
    { "wheat2", "mustard", "黄色い花が一面に咲いた畑" },
    { "wheat", "gold", "金色の麦畑" },
    { "wheat2", "gold", "金色の麦畑" },
    { "soba", "red", "赤茶色のそば畑" },
    { "wheat", "turning", "色づき始めた麦畑" },
    { "wheat2", "turning", "色づき始めた麦畑" },
    { "potato", "wither", "葉が枯れ色になったじゃがいも畑" },
    { "wheat", "stubble", "刈り取りの終わった麦わら色の畑" },
    { "wheat2", "stubble", "刈り取りの終わった麦わら色の畑" },
    { "wheat", "sprout", "麦の芽が緑の筋になった畑" },
    { "wheat", "green", "緑の畑" },
    { "wheat2", "green", "緑の畑" },
    { "potato", "green", "緑の畑" },
    { "beet", "green", "緑の畑" },
    { "soba", "green", "緑の畑" },
    { "lavender", "rest", "灰色がかった緑のラベンダー畑" },
    { "wheat", "soil", "茶色い土の畑" },
    { "wheat2", "soil", "茶色い土の畑" },
    { "potato", "soil", "茶色い土の畑" },
    { "beet", "soil", "茶色い土の畑" },
    { "soba", "soil", "茶色い土の畑" },
}
-- 野原の向こうの林の姿（木の一年の段階。林の木は一本ずつ数日ずれるので、暦の日の段階で書く）
fruitHooks.FOREST_WINDOW = {
    [0] = "葉を落とした木の間に、とがった木の濃い緑が見える",
    [1] = "淡い緑に芽吹いている",
    [2] = "明るい緑になっている",
    [3] = "濃い緑に茂っている",
    [4] = "色づき始めている",
    [5] = "赤や黄色、だいだい色に色づいている",
    [6] = "葉が散って、まばらになっている",
}
fruitHooks.farWindow = function()
    local out = {}
    local F = textHooks.fact
    local far = skyNow and skyNow.FarSeen
    if far ~= "all" and far ~= "hills" then return out end
    -- 野原の向こうの林（霧氷が付いている間は、替わったところ）
    if skyNow.RimeIce == true then
        table.insert(out, F(2, "far", "野原の向こうの林は", "枝に霧氷が付いて白くなっている", "枝に霧氷が付いて白くなり"))
    else
        local st = fruitHooks.leafStage(0)
        local body = fruitHooks.FOREST_WINDOW[st]
        if body then
            if st == 0 then
                table.insert(out, F(3, "far", "野原の向こうの林では", body, nil))
            else
                table.insert(out, F(3, "far", "野原の向こうの林は", body))
            end
        end
    end
    -- 遠くの丘の畑（雪に隠れている間は、雪の丘）
    local text = skyNow.HillFields
    if skyNow.FlowersHidden == true then
        table.insert(out, F(3, "far", "遠くの丘の畑は", "雪に覆われている", "雪に覆われ"))
    elseif type(text) == "string" then
        local stages = {}
        for crop, stage in string.gmatch(text, "(%w+):(%w+)") do stages[crop] = stage end
        local said, names = {}, {}
        for _, h in ipairs(fruitHooks.HILL_WINDOW) do
            if stages[h[1]] == h[2] and not said[h[3]] then
                said[h[3]] = true
                table.insert(names, h[3])
            end
        end
        if #names == 1 then
            table.insert(out, F(3, "far", "遠くの丘には", names[1] .. "が広がっている", nil))
        elseif #names == 2 then
            table.insert(out, F(3, "far", "遠くの丘には", names[1] .. "と" .. names[2] .. "が並んでいる", nil))
        elseif #names > 2 then
            table.insert(out, F(3, "far", "遠くの丘には", table.concat(names, "、") .. "が並んでいる", nil))
        end
    end
    -- 遠くの山並み（晴れて遠くまで見える間だけ）
    local look = fruitHooks.mountainLook()
    if look == "tip" then
        local d = ((tonumber(skyNow and skyNow.SeasonDay) or 1) - 1) % 365 + 1
        if d - fruitHooks.MOUNTAIN_FIRST_SNOW <= fruitHooks.WINDOW_NEW_DAYS then
            table.insert(out, F(2, "far", "遠くの山並みは", "頂が白くなった", "頂が白くなり"))
        else
            table.insert(out, F(3, "far", "遠くの山並みは", "頂が雪で白い", "頂が雪で白く"))
        end
    elseif look == "left" then
        table.insert(out, F(3, "far", "遠くの山並みは", "高い所に雪が少し残っている"))
    elseif look == "upper" then
        table.insert(out, F(3, "far", "遠くの山並みは", "上のほうが雪で白い", "上のほうが雪で白く"))
    elseif look == "full" then
        table.insert(out, F(3, "far", "遠くの山並みは", "すそまで雪で白い", "すそまで雪で白く"))
    elseif look == "none" then
        -- 雪の無い間も書く（2026-12-22 カノン）。雪が無いことも、見えている姿
        table.insert(out, F(3, "far", "遠くの山並みは", "青く、雪は見えない", nil))
    end
    return out
end
-- 空と地面に起きること（2026-11-23 カノン「うん」）。本物の天気から、霜・水たまり・虹・朝もやを決める（描くのは絵の側）。
-- どれも、柚月が何もしなくても起きて、何もしなくても消える。柚月の物には触らない（水たまりは、地面の絵。物をどかしたり濡らしたりしない）。
--   霜: 雪が無くて（積雪 0）、気温が -1 度以下の間。芝・野原・屋根・木の上の面が白っぽくなる。
--   水たまり: 雨の間に地面の湿り（0〜1）が増え、雨が上がると少しずつ減る（日の出ている晴れた 10 度以上の間は速く。0 度以下の間は減らない）。
--     湿りが 0.12 以上で、決まった場所（絵の側が持つ）に水たまりが出る。湿りが多いほど大きい。-1 度以下の間は、氷が張る。
--     花が雪に隠れるだけ積もっている間は、雪の下。湿りは、物の置き場所と一緒に保存する（"objects" の extra.ground）。
--     時間の進め方は、落ち葉の山の湿り・バケツの雨水と同じ（「冬の庭」の節の applySpan から、天気の記録の区切りごとに呼ばれる）。
--   虹: 日が差していて（太陽の高さ 1〜40 度）、いま雨が降っているか、40 分前までに雨の記録がある間。太陽の反対側の空に出る。
--   朝もや: 日の出の 40 分前から 2 時間半後まで・晴れ・風が弱い（時速 8km 以下）・-3〜14 度・雪が無い・地面が湿っている（湿り 0.1 以上）間。
--     柵の外の野原に、低く白くかかる。
--   ダイヤモンドダスト（2026-11-23 カノン「ダイヤモンドダストと霧氷を先に」）: 日が差していて（太陽の高さ 1〜30 度）・-13 度以下・風が弱い間。
--     空気の中に、細かい氷の粒が光る。
--   霧氷: -10 度以下・風が弱い・雨や雪が降っていない・木に葉の無い季節の、夜から昼前まで（太陽が南を過ぎると落ちる）。
--     葉の落ちた庭の木の枝（木の属性 Rime）と、遠くの林の枝が白くなる。
-- GardenSky の属性に載せる: GroundFrost（真偽）・GroundPuddles（0〜1。水たまりが出ていなければ 0）・GroundIce（真偽）・
--   Rainbow（真偽）・RainbowDir（虹の出ている方位の言葉。出ていなければ空文字）・MorningMist（真偽）・DiamondDust（真偽）・RimeIce（真偽）。
-- 虹・朝もや・ダイヤモンドダスト・霧氷は、天気が新しいときだけ（天気が届かなくなった庭で、古い「雨」のまま毎日虹が出ないように）。
-- 柚月に出るのは、空の一行（虹）・芝生と野原の説明に付く文・家の窓の文。いつ・どんな天気で起きるかは、柚月への説明に先には書かない。
-- 確かめ用: DebugFruit {wet = 0〜1}（地面の湿りを決め打ち）・{ground = "frost" / "ice" / "rainbow" / "mist" / "dust" / "rime" / "none"}（その様子だったことにする。
--   "none" で、どれも起きていないことにする）・{ground = "off"}（決め打ちをやめて、天気に戻す）。湿りは DebugWinter {hours, temp, key = "rain"} でも進む
local GROUND = {
    per = { rain = 0.5, heavy_rain = 1.5, thunder = 1.5, sleet = 0.25 }, -- 1 時間の雨で増える湿り
    dry = 0.05, -- 雨の無い 1 時間に減る湿り
    sunny = 3, -- 日の出ている晴れた暖かい間は、この倍の速さで減る
    shown = 0.12, -- 水たまりが出る湿り
    big = 0.55, -- 「あちこちに」と書く湿り
    cold = -1, -- 霜が降りる・水たまりに氷が張る気温
    rainbowMinutes = 40,
    mistWet = 0.1,
    mistWind = 8,
    dust = -13, -- ダイヤモンドダストが出る気温
    rime = -10, -- 霧氷が付く気温
    calm = 8, -- ダイヤモンドダストと霧氷の、風の強さの上限（時速 km）
}
local groundWet = 0
local groundForce = nil -- 確かめ用の決め打ち（"frost" など）
fruitHooks.groundSpan = function(rec, hours, mid)
    local gain = GROUND.per[tostring(rec.key)]
    if gain then
        groundWet = clampValue(groundWet + gain * hours, 0, 1)
        return
    end
    local temp = tonumber(rec.temp_c)
    if temp ~= nil and temp <= 0 then
        return -- 凍っている間は減らない
    end
    local sunny = temp ~= nil and temp >= 10 and (rec.sunny == true or rec.key == "clear") and (tonumber((skyBodies(mid))) or 0) > 0
    groundWet = clampValue(groundWet - GROUND.dry * (sunny and GROUND.sunny or 1) * hours, 0, 1)
end
objectsExtra.ground = {
    save = function()
        return { wet = math.floor(groundWet * 1000 + 0.5) / 1000 }
    end,
    restore = function(v)
        if type(v) == "table" and tonumber(v.wet) then
            groundWet = clampValue(tonumber(v.wet), 0, 1)
        end
    end,
}
-- 方位（北 0・東 90）の言葉
local function dirJa(deg)
    local names = { "北", "北東", "東", "南東", "南", "南西", "西", "北西" }
    return names[math.floor(((deg % 360) + 22.5) / 45) % 8 + 1]
end
-- どれも起きていないときの値（いまの様子を作れなかった回も、これを載せる。前の回の虹や朝もやを、空に残さないため）
fruitHooks.groundNone = function()
    return { GroundFrost = false, GroundPuddles = 0, GroundIce = false, Rainbow = false, RainbowDir = "", MorningMist = false,
        DiamondDust = false, RimeIce = false }
end
-- いまの空と地面の様子（publishSky が呼ぶ。w は最後に分かった天気・sky は計算したばかりの空）
fruitHooks.groundSky = function(w, sky, now)
    local out = fruitHooks.groundNone()
    local sunAlt = tonumber(sky._sunAlt) or -90
    local sunAz = tonumber(sky.SunAzimuth) or 0
    local wet = groundWet >= GROUND.shown and math.floor(groundWet * 100 + 0.5) / 100 or 0
    if groundForce then
        out.GroundFrost = groundForce == "frost"
        out.GroundIce = groundForce == "ice"
        out.GroundPuddles = (groundForce == "none" and 0) or (groundForce == "ice" and math.max(wet, 0.6)) or wet
        out.Rainbow = groundForce == "rainbow"
        out.RainbowDir = out.Rainbow and dirJa(sunAz + 180) or ""
        out.MorningMist = groundForce == "mist"
        out.DiamondDust = groundForce == "dust"
        out.RimeIce = groundForce == "rime"
        return out
    end
    if not w then
        return out -- 天気が一度も分かっていない
    end
    local temp = tonumber(w.temp_c)
    local key = tostring(w.key or "clear")
    local depth = tonumber(sky.SnowDepthCm) or 0
    local cold = temp ~= nil and temp <= GROUND.cold
    out.GroundFrost = depth <= 0 and cold
    -- 花が雪に隠れるだけ積もっている間は、水たまりも雪の下（花壇の文と同じ境目）
    if wet > 0 and sky.FlowersHidden ~= true then
        out.GroundPuddles = wet
        out.GroundIce = cold
    end
    if sky._fresh ~= true then
        return out -- 虹と朝もやは、天気が新しいときだけ
    end
    -- 虹: 日が差していて、いま雨か、少し前まで雨
    local shining = w.sunny == true or key == "clear"
    if shining and sunAlt >= 1 and sunAlt <= 40 and key ~= "snow" and key ~= "fog" then
        local rained = GROUND.per[key] ~= nil
        local items = snowHooks.weatherLog or {}
        for i = #items, 1, -1 do
            local t = tonumber(items[i].t)
            if not t or t < now - GROUND.rainbowMinutes * 60 then break end
            if t <= now and GROUND.per[tostring(items[i].key)] ~= nil then
                rained = true
                break
            end
        end
        if rained then
            out.Rainbow = true
            out.RainbowDir = dirJa(sunAz + 180)
        end
    end
    -- 朝もや: 雨で湿った地面・晴れて風の弱い、冷えた朝
    local wind = tonumber(w.wind_kmh)
    if key == "clear" and depth <= 0 and temp ~= nil and temp >= -3 and temp <= 14 and wind ~= nil and wind <= GROUND.mistWind
        and groundWet >= GROUND.mistWet and sunAlt > -6 and sunAz % 360 < 180 then
        local before = tonumber((skyBodies(now - 9000))) -- 2 時間半前の太陽の高さ
        if before ~= nil and before < 0 then
            out.MorningMist = true
        end
    end
    -- ダイヤモンドダスト: よく冷えた、日の差している風の弱い間
    local calm = wind ~= nil and wind <= GROUND.calm
    if temp ~= nil and temp <= GROUND.dust and calm and shining and sunAlt >= 1 and sunAlt <= 30 then
        out.DiamondDust = true
    end
    -- 霧氷: 夜の間に付いて、太陽が南を過ぎるまで残る。木に葉の無い季節だけ（遠くの林の絵と、同じ段階の見方）
    if temp ~= nil and temp <= GROUND.rime and calm and (key == "clear" or key == "cloudy" or key == "fog")
        and (sunAlt < 0 or sunAz % 360 < 180) and fruitHooks.leafStage(0) == 0 then
        out.RimeIce = true
    end
    return out
end
-- 霧氷を、葉の落ちた庭の木に載せる（木の属性 Rime。絵と説明が同じ値を見る。publishSky が呼ぶ）
fruitHooks.rimeTrees = function(rime)
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("BasePart") and part:GetAttribute("RenderRole") == "Tree" then
            local on = rime == true and tonumber(part:GetAttribute("Leaf")) == 0
            if (part:GetAttribute("Rime") == true) ~= on then
                part:SetAttribute("Rime", on)
            end
        end
    end
end
-- 柚月が読む文（空に載っている値を見る。絵と同じ出どころ）
-- 芝生の説明に付ける文
fruitHooks.groundLawnText = function()
    if not skyNow then return "" end
    local text = ""
    if skyNow.GroundFrost == true then
        text = text .. "霜が降りて、白っぽく見える。"
    end
    if skyNow.DiamondDust == true then
        text = text .. "空気の中で、細かい氷の粒（ダイヤモンドダスト）が、日の光に光っている。"
    end
    local p = tonumber(skyNow.GroundPuddles) or 0
    if p > 0 then
        if skyNow.GroundIce == true then
            text = text .. "水たまりに、氷が張っている。"
        elseif GROUND.per[tostring(skyNow.WeatherKey)] ~= nil then -- いま雨が降っている
            text = text .. (p >= GROUND.big and "あちこちに、水たまりができている。" or "ところどころに、小さな水たまりができている。")
        elseif p >= GROUND.big then
            text = text .. "雨のあとで、あちこちに水たまりができている。"
        else
            text = text .. "雨のあとで、ところどころに小さな水たまりが残っている。"
        end
    end
    return text
end
-- 野原の説明に付ける文
fruitHooks.groundMeadowText = function()
    if not skyNow then return "" end
    local text = ""
    if skyNow.GroundFrost == true then
        text = text .. "霜が降りて、白っぽく見える。"
    end
    if skyNow.MorningMist == true then
        text = text .. "朝もやが、低くかかっている。"
    end
    if skyNow.RimeIce == true then
        text = text .. "野原の向こうの林は、枝に霧氷が付いて、白くなっている。"
    end
    return text
end
-- 空の一行に足す言葉（虹・ダイヤモンドダスト）
fruitHooks.groundSkyPart = function(s)
    local parts = {}
    if s and s.Rainbow == true and type(s.RainbowDir) == "string" and s.RainbowDir ~= "" then
        table.insert(parts, s.RainbowDir .. "の空に虹")
    end
    if s and s.DiamondDust == true then
        table.insert(parts, "ダイヤモンドダスト")
    end
    return table.concat(parts, "・")
end
-- 霧氷の付いている木が、柵の中にあるか（家の窓の文が使う。木に載っている値を見る）
local function rimeShown()
    for _, name in ipairs({ "Tree_1", "Tree_2" }) do
        local tree = findWorkspaceChild(name)
        if tree and tree:GetAttribute("Rime") == true then
            return true
        end
    end
    return false
end
-- 霧氷の付いている庭の木があるか（家の窓の文の、木の一文が使う）
fruitHooks.rimeShown = rimeShown
-- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。ダイヤモンドダストは動いている物、
-- 虹・朝もや・霜・水たまりは替わったところ。霧氷は、庭の木の一文（textHooks.treeWindow）に入る
fruitHooks.groundWindow = function(sky)
    local out = {}
    if not sky then return out end
    local F = textHooks.fact
    if sky.DiamondDust == true then
        table.insert(out, F(1, "air", "空気の中では", "ダイヤモンドダストが光っている"))
    end
    if sky.Rainbow == true and type(sky.RainbowDir) == "string" and sky.RainbowDir ~= "" then
        table.insert(out, F(2, "sky", sky.RainbowDir .. "の空には", "虹が出ている"))
    end
    if sky.MorningMist == true then
        table.insert(out, F(2, "far", "野原には", "朝もやがかかっている"))
    end
    if sky.GroundFrost == true then
        table.insert(out, F(2, "lawn", "芝には", "霜が降りている", "霜が降り", "frost"))
    end
    local p = tonumber(sky.GroundPuddles) or 0
    if p > 0 then
        if sky.GroundIce == true then
            table.insert(out, F(2, "lawn", "水たまりには", "氷が張っている", "氷が張り"))
        else
            table.insert(out, F(2, "lawn", "庭には", "水たまりができている", "水たまりができ"))
        end
    end
    return out
end
fruitHooks.groundDebug = function(d)
    if tonumber(d.wet) then
        groundWet = clampValue(tonumber(d.wet), 0, 1)
    end
    if type(d.ground) == "string" then
        groundForce = d.ground ~= "off" and d.ground or nil
    end
end
-- 虫と渡り鳥（2026-11-23 カノン「いいよ」）。「柚月に構わず現れて消える」組: 蝶・とんぼ・蛍・渡り鳥の群れ（描くのは絵の側）。
-- どれも、暦と本物の天気と時刻から決まって、柚月が何もしなくても来て、何もしなくてもいなくなる。
-- 柚月には寄らず・逃げず、柚月の物にも触らない。名前のある物にはしない（来ている所の物の説明に、一文が付くだけ）。
--   蝶: 5月10日〜9月30日・花壇に花が咲いている間・日の高い間（太陽の高さ 12 度以上）・晴れか曇り・14 度以上・風が時速 18km 以下。
--     20 分ごとのくじで、花壇のどれか 1 つに 1〜3 匹（来ない区切りもある）。種類は時期ごと: 白（モンシロチョウ）・黄（モンキチョウ）・
--     黄と黒（キアゲハ。6〜8月）・赤茶に目玉の模様（クジャクチョウ。7月15日〜）。花壇の属性 Butterfly（"white:2" の形。来ていなければ空文字）。
--   とんぼ: 日の出ている間（太陽の高さ 8 度以上）・晴れか曇り・風が時速 18km 以下。30 分ごとのくじ。
--     青くて細いとんぼ（イトトンボ。6月20日〜8月15日・16 度以上）は池の上。池の属性 Dragonfly（"blue"）。
--     赤いとんぼ（アキアカネ。8月20日〜10月20日・10 度以上）は、柵の柱の先（くじで 5 本ほど。柱の属性 Dragonfly = "red"）と、
--     芝生の上（芝生の属性 Dragonfly = "red"）。
--   蛍: 7月1日〜8月10日・暗くなってから 3 時間半の間・15 度以上・風が時速 10km 以下・雨や雪でない夜。その夜に出るかは日ごとのくじ（4 夜に 3 夜）。
--     池のまわり。数は時期で変わる（7月の半ばがいちばん多い）。池の属性 Fireflies（0〜1。出ていなければ 0）。
--   渡り鳥の群れ: 3月25日〜4月25日は北へ・10月5日〜11月5日は南へ。日ごとのくじ（5 日に 2 日）に当たった日の、朝か午後の 1 時間 45 分の間、
--     8 分ごとに群れが空を渡る（来ない回もある）。晴れか曇りの、日の出ている間だけ。ハクチョウかガン。
--     GardenSky の属性 Flock（"north" / "south" / 空文字）・FlockKind（"swan" / "goose"）・FlockCount（羽の数）・
--     FlockAt（"x,z"。群れの先頭の、庭の真ん中から見た場所。高さは PASS.flock.height で、絵の側と同じ数字）。
-- どれも、天気が新しくて、気温と風の強さが分かっているときだけ（天気が届かなくなった庭で、同じ蝶がいつまでも残らないように）。
-- 花が雪に隠れるだけ積もっている間は、虫は来ない。
-- 柚月に出るのは、花壇・池・柵の柱・芝生の説明に付く文、空の一行（渡り鳥）、家の窓の文。いつ・どんな天気で来るかは、柚月への説明に先には書かない。
-- 確かめ用: DebugFruit {passers = "white" / "yellow" / "swallowtail" / "peacock" / "blue" / "red" / "fireflies" / "north" / "south" / "none"}
--   （それが来ていることにする。"white,red" のように並べられる。"goose" を並べると、群れがガンになる。"none" で、どれも来ていないことにする）・
--   {passers = "off"}（決め打ちをやめて、暦と天気に戻す）・{flockU = 0〜1}（群れが空のどこまで渡ったかを決め打ちにする。-1 で戻す）・
--   {passersClock = 0〜24}（今日のその時刻だったことにして、暦と天気とくじで決める。-1 で戻す。日付は DebugFruit {day} で）・
--   {passersShift = 日数}（passersClock と一緒に使う。くじの日を、その日数だけ先へずらす）
do
    local PASS = {
        butterfly = { from = 130, to = 273, alt = 12, temp = 14, wind = 18, block = 1200, chance = 0.55 },
        dragonfly = { alt = 8, wind = 18, block = 1800, chance = 0.6, posts = 5,
            blue = { from = 171, to = 227, temp = 16 }, red = { from = 232, to = 293, temp = 10 } },
        firefly = { from = 182, to = 222, peak0 = 193, peak1 = 209, temp = 15, wind = 10, hours = 3.5, chance = 0.75 },
        flock = { north = { 84, 115 }, south = { 278, 309 }, chance = 0.4, slots = { { 6.5, 8.25 }, { 14.5, 16.25 } },
            wave = 480, pass = 0.7, far = 850, side = 220, height = 260, swan = 0.65 },
    }
    -- 蝶の種類と、来る時期（年の何日目から何日目まで）
    local BUTTERFLY_KINDS = { { "white", 130, 273 }, { "yellow", 130, 273 }, { "swallowtail", 152, 243 }, { "peacock", 196, 273 } }
    local BUTTERFLY_JA = { white = "白い蝶（モンシロチョウ）", yellow = "黄色い蝶（モンキチョウ）",
        swallowtail = "黄色と黒の大きな蝶（キアゲハ）", peacock = "赤茶色の羽に目玉の模様のある蝶（クジャクチョウ）" }
    -- 家の窓からは遠いので、色だけ
    local BUTTERFLY_FAR = { white = "白い蝶", yellow = "黄色い蝶", swallowtail = "黄色と黒の蝶", peacock = "赤茶色の蝶" }
    local FLOCK_JA = { swan = "ハクチョウ", goose = "ガン" }
    local HEADING_JA = { north = "北", south = "南" }
    local force = nil -- 確かめ用の決め打ち（名前の集まり）
    local forceU = nil
    local forceClock = nil -- 確かめ用: 時刻（時）の決め打ち
    local forceShift = 0 -- 確かめ用: くじの日のずらし（日）

    -- 名前（日付など）から決まる乱数（「冬の庭」の節の prng と同じ作り。あちらは、この節からは呼べない）
    local function rollOf(seedText)
        local s = 7
        for i = 1, #seedText do
            s = (s * 31 + string.byte(seedText, i)) % 2147483647
        end
        s = s % 2147483646 + 1
        for _ = 1, 3 do s = (s * 16807) % 2147483647 end
        return function()
            s = (s * 16807) % 2147483647
            return s / 2147483647
        end
    end

    -- その役の、庭に出ている物（名前の順）
    local function partsOf(role)
        local list = {}
        for _, part in ipairs(Workspace:GetChildren()) do
            if part:IsA("BasePart") and part:GetAttribute("RenderRole") == role and part:GetAttribute("AtHome") ~= true then
                table.insert(list, part)
            end
        end
        table.sort(list, function(a, b) return a.Name < b.Name end)
        return list
    end

    -- どれも来ていないときの値（いまの様子を作れなかった回も、これを載せる。前の回の蝶や群れを、庭に残さないため）
    fruitHooks.passersNone = function()
        return { bed = "", butterfly = "", pond = "", fireflies = 0, lawn = "", posts = {},
            sky = { Flock = "", FlockKind = "", FlockCount = 0, FlockAt = "" } }
    end

    -- 赤いとんぼの止まる柱を、くじで選ぶ（r は、その区切りの乱数）
    local function redPosts(out, r)
        local posts = partsOf("FencePost")
        if #posts == 0 then
            return
        end
        -- 柱の番号を、決まった数だけ引く（同じ柱を二度引いたら、その分だけ少なくなる）
        for _ = 1, PASS.dragonfly.posts do
            out.posts[posts[1 + math.floor(r() * #posts) % #posts].Name] = true
        end
    end

    -- 群れを空に置く。u は、空のどこまで渡ったか（0〜1）。side は、横へのずれ（0〜1）
    local function putFlock(out, heading, kind, count, u, side)
        local F = PASS.flock
        local x = (side * 2 - 1) * F.side
        local z = (heading == "north" and -1 or 1) * F.far * (1 - 2 * u) -- 北は +Z
        out.sky.Flock = heading
        out.sky.FlockKind = kind
        out.sky.FlockCount = count
        out.sky.FlockAt = string.format("%d,%d", math.floor(x + 0.5), math.floor(z + 0.5))
    end

    -- いま来ている物（publishSky が呼ぶ。w は最後に分かった天気・sky は計算したばかりの空）
    fruitHooks.passersSky = function(w, sky, now)
        local out = fruitHooks.passersNone()
        local sunAlt = tonumber(sky._sunAlt) or -90
        local day = (fruitHooks.seasonDay() - 1) % 365 + 1
        local dayIndex = math.floor((now + JST_OFFSET) / 86400)
        if forceClock then
            dayIndex = dayIndex + forceShift
            now = dayIndex * 86400 - JST_OFFSET + math.floor(forceClock * 3600)
            sunAlt = tonumber((skyBodies(now))) or -90
        end
        local sec = (now + JST_OFFSET) % 86400
        if force then
            for name in pairs(force) do
                if BUTTERFLY_JA[name] then
                    local beds = partsOf("FlowerBed")
                    if #beds > 0 then
                        out.bed = beds[1].Name
                        out.butterfly = name .. ":2"
                    end
                elseif name == "blue" then
                    out.pond = "blue"
                elseif name == "red" then
                    out.lawn = "red"
                    redPosts(out, rollOf("dragonfly:" .. math.floor(now / PASS.dragonfly.block)))
                elseif name == "fireflies" then
                    out.fireflies = 1
                elseif name == "north" or name == "south" then
                    local u = forceU or ((sec % PASS.flock.wave) / PASS.flock.wave)
                    putFlock(out, name, force.goose and "goose" or "swan", 11, clampValue(u, 0, 1), 0.3)
                end
            end
            return out
        end
        if not w or sky._fresh ~= true then
            return out -- 天気が新しいときだけ
        end
        local temp = tonumber(w.temp_c)
        local wind = tonumber(w.wind_kmh)
        if temp == nil or wind == nil then
            return out
        end
        local key = tostring(w.key or "clear")
        local fair = key == "clear" or key == "cloudy"
        local bare = sky.FlowersHidden ~= true -- 花が雪に隠れるだけ積もっていない

        -- 蝶: 花の咲いている花壇のどれか 1 つに
        local B = PASS.butterfly
        if fair and bare and sky.FlowerStage == 3 and day >= B.from and day <= B.to and sunAlt >= B.alt and temp >= B.temp and wind <= B.wind then
            local r = rollOf("butterfly:" .. math.floor(now / B.block))
            local hit, kindPick, bedPick, countPick = r(), r(), r(), r()
            local beds = partsOf("FlowerBed")
            local kinds = {}
            for _, k in ipairs(BUTTERFLY_KINDS) do
                if day >= k[2] and day <= k[3] then table.insert(kinds, k[1]) end
            end
            if hit < B.chance and #beds > 0 and #kinds > 0 then
                out.bed = beds[1 + math.floor(bedPick * #beds) % #beds].Name
                out.butterfly = kinds[1 + math.floor(kindPick * #kinds) % #kinds] .. ":" .. (1 + math.floor(countPick * 3) % 3)
            end
        end

        -- とんぼ: 夏は池の上の青いとんぼ、秋は柵と芝生の赤いとんぼ
        local D = PASS.dragonfly
        if fair and bare and sunAlt >= D.alt and wind <= D.wind then
            local r = rollOf("dragonfly:" .. math.floor(now / D.block))
            if r() < D.chance then
                if day >= D.blue.from and day <= D.blue.to and temp >= D.blue.temp then
                    out.pond = "blue"
                elseif day >= D.red.from and day <= D.red.to and temp >= D.red.temp then
                    out.lawn = "red"
                    redPosts(out, r)
                end
            end
        end

        -- 蛍: 暗くなってからしばらくの間、池のまわりに
        local F = PASS.firefly
        if bare and (fair or key == "fog") and day >= F.from and day <= F.to and sunAlt <= -6 and temp >= F.temp and wind <= F.wind then
            local before = tonumber((skyBodies(now - F.hours * 3600))) -- 3 時間半前の太陽の高さ（まだ暗くなっていなかった）
            local night = math.floor((now + JST_OFFSET - 43200) / 86400) -- 夜は、日付をまたいでも一つに数える
            if before ~= nil and before > -6 and rollOf("firefly:" .. night)() < F.chance then
                local amount = 1
                if day < F.peak0 then
                    amount = 0.35 + 0.65 * (day - F.from) / (F.peak0 - F.from)
                elseif day > F.peak1 then
                    amount = 0.35 + 0.65 * (F.to - day) / (F.to - F.peak1)
                end
                out.fireflies = math.floor(amount * 20 + 0.5) / 20
            end
        end

        -- 渡り鳥の群れ: 当たった日の、朝か午後のひととき
        local K = PASS.flock
        local heading = nil
        if day >= K.north[1] and day <= K.north[2] then
            heading = "north"
        elseif day >= K.south[1] and day <= K.south[2] then
            heading = "south"
        end
        if heading and fair and sunAlt > 0 then
            local r = rollOf("flock:" .. dayIndex)
            local hit, slotPick, kindPick = r(), r(), r()
            local slot = K.slots[1 + math.floor(slotPick * #K.slots) % #K.slots]
            local since = sec - slot[1] * 3600
            if hit < K.chance and since >= 0 and sec < slot[2] * 3600 then
                local rw = rollOf("flock:" .. dayIndex .. ":" .. math.floor(since / K.wave))
                local pass, side, count = rw(), rw(), rw()
                if pass < K.pass then
                    putFlock(out, heading, kindPick < K.swan and "swan" or "goose", 7 + 2 * (math.floor(count * 5) % 5),
                        (since % K.wave) / K.wave, side)
                end
            end
        end
        return out
    end

    -- 来ている物を、庭の物に載せる（花壇の Butterfly・池の Dragonfly と Fireflies・芝生と柵の柱の Dragonfly。
    -- 絵と説明が同じ値を見る。publishSky が呼ぶ）。一度も来ていない物には、属性を作らない
    fruitHooks.passersApply = function(st)
        local function setText(part, name, value)
            if (part:GetAttribute(name) or "") ~= value then
                part:SetAttribute(name, value)
            end
        end
        local function apply(part)
            local role = part:GetAttribute("RenderRole")
            if role == "FlowerBed" then
                setText(part, "Butterfly", st.bed == part.Name and st.butterfly or "")
            elseif role == "Pond" then
                setText(part, "Dragonfly", st.pond)
                if (tonumber(part:GetAttribute("Fireflies")) or 0) ~= st.fireflies then
                    part:SetAttribute("Fireflies", st.fireflies)
                end
            elseif role == "Lawn" then
                setText(part, "Dragonfly", st.lawn)
            elseif role == "FencePost" then
                setText(part, "Dragonfly", st.posts[part.Name] == true and "red" or "")
            end
        end
        -- 物ごとに受け止める（一つの物で失敗しても、ほかの物の虫を消し残さない。Codex 1 巡目）
        for _, part in ipairs(Workspace:GetChildren()) do
            if part:IsA("BasePart") then
                pcall(apply, part)
            end
        end
    end

    -- 柚月が読む文（庭の物に載っている値を見る。絵と同じ出どころ）
    local function butterflyOf(part)
        return string.match(tostring(part:GetAttribute("Butterfly") or ""), "^(%a+):")
    end
    -- 花壇の説明に付ける文
    fruitHooks.passersBedText = function(part)
        local ja = BUTTERFLY_JA[butterflyOf(part) or ""]
        return ja and ("花に、" .. ja .. "が来ている。") or ""
    end
    -- 池の説明に付ける文
    fruitHooks.passersPondText = function(part)
        local text = ""
        if part:GetAttribute("Dragonfly") == "blue" then
            text = text .. "水の上を、青くて細いとんぼ（イトトンボ）が飛んでいる。"
        end
        if (tonumber(part:GetAttribute("Fireflies")) or 0) > 0 then
            text = text .. "まわりの暗がりで、蛍の光が、点いたり消えたりしている。"
        end
        return text
    end
    -- 柵の柱の説明に付ける文
    fruitHooks.passersPostText = function(part)
        return part:GetAttribute("Dragonfly") == "red" and "この柱の先に、赤いとんぼ（アキアカネ）が止まっている。" or ""
    end
    -- 芝生の説明に付ける文
    fruitHooks.passersLawnText = function(part)
        return part:GetAttribute("Dragonfly") == "red" and "赤いとんぼ（アキアカネ）が、何匹も飛んでいる。" or ""
    end
    -- 群れが空のどこにいるか（「南の空」「頭の上」）。場所が読めなければ nil
    local function flockPlace(s)
        local x, z = string.match(tostring(s.FlockAt or ""), "^(-?%d+),(-?%d+)$")
        x, z = tonumber(x), tonumber(z)
        if not x or not z then
            return nil
        end
        local elev = math.atan(PASS.flock.height / math.max(math.sqrt(x * x + z * z), 1)) / DEG
        if elev >= 55 then
            return "頭の上"
        end
        return dirJa(atan2(-x, z) / DEG) .. "の空" -- 北は +Z・東は -X
    end
    -- 空の一行に足す言葉（渡り鳥の群れ）
    fruitHooks.passersSkyPart = function(s)
        if not s or not HEADING_JA[s.Flock] then
            return ""
        end
        local place = flockPlace(s)
        if not place then
            return ""
        end
        return place .. "を" .. HEADING_JA[s.Flock] .. "へ渡る" .. (FLOCK_JA[s.FlockKind] or "鳥") .. "の群れ"
    end
    -- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact。どれも動いている物）。
    -- 蝶は、来ている花壇（bed）と呼び名（far）を別に返す（花壇の花の一文と一つにまとめるため。textHooks.window）
    fruitHooks.passersWindow = function(sky)
        local out = {}
        if not sky or sky.DayPhase == nil then
            return out, nil
        end
        local F = textHooks.fact
        local dark = sky.DayPhase == "night"
        if not dark and HEADING_JA[sky.Flock] and flockPlace(sky) then -- 場所が読めるときだけ（空の一行・絵と同じ見方）
            table.insert(out, F(1, "sky", "空を", "鳥の群れが" .. HEADING_JA[sky.Flock] .. "へ渡っていく"))
        end
        local pond = findWorkspaceChild("Pond")
        if pond and (tonumber(pond:GetAttribute("Fireflies")) or 0) > 0 then
            table.insert(out, F(1, "pond", "池のあたりでは", "黄緑の小さな光が点いたり消えたりしている"))
        end
        local butterfly = nil
        if not dark then
            for _, bed in ipairs(partsOf("FlowerBed")) do
                local far = BUTTERFLY_FAR[butterflyOf(bed) or ""]
                if far then
                    butterfly = { bed = bed, far = far }
                    break
                end
            end
            local lawn = findWorkspaceChild("Lawn")
            if lawn and lawn:GetAttribute("Dragonfly") == "red" then
                table.insert(out, F(1, "lawn", "庭を", "赤いとんぼが飛んでいる"))
            end
        end
        return out, butterfly
    end
    fruitHooks.passersDebug = function(d)
        if type(d.passers) == "string" then
            force = nil
            if d.passers ~= "off" then
                force = {}
                for name in string.gmatch(d.passers, "%a+") do
                    force[name] = true
                end
            end
        end
        if tonumber(d.flockU) then
            local u = tonumber(d.flockU)
            forceU = (u >= 0 and u <= 1) and u or nil
        end
        if tonumber(d.passersClock) then
            local h = tonumber(d.passersClock)
            forceClock = (h >= 0 and h < 24) and h or nil
        end
        if tonumber(d.passersShift) then
            forceShift = math.floor(tonumber(d.passersShift))
        end
    end
end
-- 花壇の花の種類（咲いている間の姿）。同じ暦で替わる:
--   3月1日〜5月31日 チューリップ・6月1日〜 今までの花・7月15日〜 ひまわり・9月1日〜2月末 コスモス
--   （花の年は、「花の季節」と同じく 3月1日で切り替わる。雪に埋もれない土地の庭で、咲いたままの花が元日に替わらないように。
--    雪の積もる庭では、冬の雪で花が終わり、春に芽から育ち直すので、冬のコスモスは見えない。Codex 2 巡目）
-- 花壇ごとに 2 日ずつずらす（FlowerBed_1 から順に）。花壇の属性 FlowerKind に載せる（絵と説明が同じ値を見る）。
-- 咲くかどうか（芽・つぼみ・花・雪で終わる）は「花の季節」の節が決める。ここは、咲いたときの種類だけ
fruitHooks.FLOWER_KINDS = { { 152, "mixed" }, { 196, "sunflower" }, { 244, "cosmos" } }
fruitHooks.FLOWER_YEAR_START = 60 -- 3月1日
fruitHooks.FLOWER_KIND_JA = { tulip = "チューリップ", sunflower = "ひまわり", cosmos = "コスモス" }
fruitHooks.flowerKind = function(shift)
    local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1
    local kind = d >= fruitHooks.FLOWER_YEAR_START and "tulip" or "cosmos"
    for _, k in ipairs(fruitHooks.FLOWER_KINDS) do
        if d >= k[1] then kind = k[2] end
    end
    return kind
end
fruitHooks.LEAF_TONE_JA = { [0] = "赤く", [1] = "だいだい色に", [2] = "黄色く", [3] = "赤く", [4] = "黄色く" }
-- 木の説明に付ける一文（夏の緑の間と、Leaf の無い木は空）
fruitHooks.leafText = function(part)
    local sakura = tonumber(part:GetAttribute("Sakura"))
    if sakura == 1 then
        return "いまは、枝に桜のつぼみが付いている。"
    elseif sakura == 2 then
        return "いまは、桜の花が咲いている。"
    elseif sakura == 3 then
        return "いまは、桜の花が散って、枝に若葉が出ている。"
    end
    local stage = tonumber(part:GetAttribute("Leaf"))
    if stage == 0 and part:GetAttribute("Rime") == true then
        -- 霧氷（「空と地面に起きること」の節が、木の属性 Rime に載せる）
        return "いまは、葉の落ちた枝に霧氷が付いて、白くなっている。"
    elseif stage == 0 then
        return "いまは、葉が落ちて、枝だけになっている。"
    elseif stage == 1 then
        return "いまは、枝に小さな若葉が出ている。"
    elseif stage == 2 then
        return "いまは、明るい緑の若葉が茂っている。"
    elseif stage == 4 then
        return "いまは、葉が色づき始めている。"
    elseif stage == 5 then
        return "いまは、葉が" .. (fruitHooks.LEAF_TONE_JA[tonumber(part:GetAttribute("LeafTone")) or -1] or "赤く") .. "色づいている。"
    elseif stage == 6 then
        return "いまは、葉が散って、枝に少しだけ残っている。"
    end
    return ""
end
-- 家の窓の文の材料: 柵の中の 2 本（Tree_1・Tree_2）の様子（木に載っている値を見る。説明・絵と同じ出どころ）。
-- 文にするのは「家の窓から見える庭」の節の textHooks.treeWindow。
--   leaf … 木の一年の段階（Leaf）、age … その段階になって何日目か（暦と木ごとのずれから。同じ日なら同じ答え）、
--   tone … 紅葉の色（LeafTone）、sakura … 桜の段階（Sakura。桜の木だけ）、sakuraAge … 桜がその段階になって何日目か
fruitHooks.treeState = function()
    local out = {}
    for _, name in ipairs({ "Tree_1", "Tree_2" }) do
        local tree = findWorkspaceChild(name)
        local leaf = tree and tonumber(tree:GetAttribute("Leaf"))
        if leaf then
            local shift = (tonumber(TREE_PROP_SEEDS[name]) or 0) % 7 - 3
            local rec = { name = name, leaf = leaf, tone = tonumber(tree:GetAttribute("LeafTone")),
                age = fruitHooks.stageAge(function(k) return fruitHooks.leafStage(shift + k) end) }
            if name == fruitHooks.SAKURA_TREE then
                rec.sakura = tonumber(tree:GetAttribute("Sakura")) or 0
                rec.sakuraAge = fruitHooks.stageAge(function(k) return fruitHooks.sakuraStage(k) end)
            end
            table.insert(out, rec)
        end
    end
    return out
end

fruitHooks.blossomShown = function()
    for name in pairs(YUZU_SLOTS) do
        local tree = findWorkspaceChild(name)
        if tree and tree:GetAttribute("Blossom") == 2 then
            return true
        end
    end
    for s in pairs(sprouts) do
        if s.Parent and s:GetAttribute("Blossom") == 2 then
            return true
        end
    end
    return false
end

local function ripeColor(r)
    local a, b = FRUIT_GREEN, FRUIT_YELLOW
    return Color3.new(a.R + (b.R - a.R) * r, a.G + (b.G - a.G) * r, a.B + (b.B - a.B) * r)
end

local function setRipeness(f, r)
    f:SetAttribute("Ripeness", math.floor(r * 100 + 0.5) / 100)
    f.Color = ripeColor(r)
end

local function createYuzu(name, pos)
    local existing = findWorkspaceChild(name)
    if existing then
        return existing
    end
    local f = Instance.new("Part")
    f.Name = name
    f.Shape = Enum.PartType.Ball
    f.Size = Vector3.new(FRUIT_SIZE, FRUIT_SIZE, FRUIT_SIZE)
    f.Position = pos
    f.Anchored = false
    f.Material = Enum.Material.SmoothPlastic
    f.Color = FRUIT_YELLOW
    f.CustomPhysicalProperties = PhysicalProperties.new(FRUIT_DENSITY, 0.8, 0.25, 1.0, 1.0)
    setPickupMetadata(f, "Yuzu", "Yuzu")
    f.Parent = Workspace
    trackedBlocks[f] = true
    local n = tonumber(string.match(name, "^Yuzu_(%d+)$"))
    if n and n > yuzuCounter then
        yuzuCounter = n
    end
    return f
end

-- 雪に埋もれた芽（2026-11-20 カノン了承）: 双葉（sprout）と苗（seedling）は、花が雪に隠れる積雪の間
-- （空の FlowersHidden。花壇と同じ値）、属性 Absent を立てる。サテライトは Absent の物を見回しの一覧に出さず、
-- renderer は描かない（春に雪が解けると、知らない双葉が出てくる）。若木から先は雪から出ているので立てない。
-- 育つのは今まで通り本物の日数で進む（雪の下でも止めない）。芽の段階には当たり判定が無いので、隠しても食い違わない
local SPROUT_BURIED_STAGES = { sprout = true, seedling = true }
local function applySproutSnow(s)
    local buried = SPROUT_BURIED_STAGES[s:GetAttribute("SproutStage")] == true and skyNow ~= nil and skyNow.FlowersHidden == true
    if s:GetAttribute("Absent") ~= buried then
        s:SetAttribute("Absent", buried)
    end
end

-- 芽の段階（芽が出てからの日数で決まる）に合わせて、大きさ・当たり判定・茂みを変える
local function applySproutStage(s)
    local born = tonumber(s:GetAttribute("SproutedAt")) or os.time()
    local days = (os.time() - born) / 86400
    local stage = SPROUT_STAGES[1]
    for _, st in ipairs(SPROUT_STAGES) do
        if days >= st[1] then stage = st end
    end
    local ground = tonumber(s:GetAttribute("GroundY")) or 0
    local h, r = stage[3], stage[4]
    local w = stage[5] and math.max(0.25, h * 0.12) or 0.4
    s.Size = Vector3.new(w, h, w)
    local x, z = s.Position.X, s.Position.Z
    s.CFrame = CFrame.new(x, ground + h / 2, z)
    s.CanCollide = stage[5]
    s:SetAttribute("SproutStage", stage[2])
    if r > 0 then
        s:SetAttribute("CanopyY", round1(ground + h + r * 0.55))
        s:SetAttribute("CanopyR", r)
    end
    applySproutSnow(s)
    return stage[2]
end

local function createSprout(name, x, groundY, z, sproutedAt)
    local existing = findWorkspaceChild(name)
    local s = existing or Instance.new("Part")
    s.Name = name
    s.Anchored = true
    s.Material = Enum.Material.SmoothPlastic
    s.Color = Color3.fromRGB(110, 180, 80)
    s.Position = Vector3.new(x, groundY + 0.2, z)
    s:SetAttribute("RenderRole", "YuzuSprout")
    s:SetAttribute("SproutedAt", sproutedAt)
    s:SetAttribute("GroundY", groundY)
    s.Parent = Workspace
    sprouts[s] = true
    applySproutStage(s)
    local n = tonumber(string.match(name, "^YuzuSprout_(%d+)$"))
    if n and n > sproutCounter then
        sproutCounter = n
    end
    return s
end

-- 実の付く所: 庭の柚子の木と、芽から育ちきった木（茂みの球の表面に、名前で決まった向きで GROWN_TREE_SLOTS 個）
local function treeSlots()
    local all = {}
    -- YUZU_SLOTS は木が最初の場所（trees の並び・幹の中心の高さ 2）にあるときの位置。模様替えで木が動いたら、
    -- 最初の場所からのずれを木の今の場所と向きに当てて求める
    local home = {}
    for _, t in ipairs(trees) do home[t[1]] = Vector3.new(t[2], 2, t[3]) end
    for name, pts in pairs(YUZU_SLOTS) do
        local tree = findWorkspaceChild(name)
        local list = {}
        for _, p in ipairs(pts) do
            local v = Vector3.new(p[1], p[2], p[3])
            if tree and home[name] then
                v = tree.CFrame * (v - home[name])
            end
            table.insert(list, v)
        end
        all[name] = list
    end
    for s in pairs(sprouts) do
        if s.Parent and s:GetAttribute("SproutStage") == "tree" then
            local cy, cr = tonumber(s:GetAttribute("CanopyY")), tonumber(s:GetAttribute("CanopyR"))
            if cy and cr then
                local list = {}
                local seed = 0
                for c in string.gmatch(s.Name, ".") do seed = (seed * 31 + string.byte(c)) % 360 end
                for i = 1, GROWN_TREE_SLOTS do
                    local a = math.rad(seed + i * (360 / GROWN_TREE_SLOTS))
                    local el = math.rad(-20 + (i % 2) * 25)
                    local d = Vector3.new(math.cos(a) * math.cos(el), math.sin(el), math.sin(a) * math.cos(el))
                    table.insert(list, Vector3.new(s.Position.X, cy, s.Position.Z) + d * (cr + 0.05))
                end
                all[s.Name] = list
            end
        end
    end
    return all
end

local function slotKey(tree, i)
    return tree .. ":" .. i
end

local function attachFruit(tree, i, pos, ripe)
    yuzuCounter = yuzuCounter + 1
    local f = createYuzu("Yuzu_" .. yuzuCounter, pos)
    f.Anchored = true
    f.CanCollide = false -- 木に付いている間は、体や物が通り抜ける（下に立てるように）。当たりは下の見張りで見る
    f.CFrame = CFrame.new(pos)
    f:SetAttribute("OnTree", true)
    f:SetAttribute("FromTree", tree)
    f:SetAttribute("Slot", i)
    setRipeness(f, ripe)
    fruitsOnTree[slotKey(tree, i)] = f
    return f
end

local fruitGhost = {} -- 実 -> 当たり判定を戻す時刻
-- 木から離れて、ふつうの物になる
local function detachFruit(f)
    local key = slotKey(tostring(f:GetAttribute("FromTree")), tonumber(f:GetAttribute("Slot")) or 0)
    if fruitsOnTree[key] == f then
        fruitsOnTree[key] = nil
    end
    fruitPicked[key] = os.time()
    f:SetAttribute("OnTree", false)
    f.Anchored = false
    f.CanCollide = true
    fruitRest[f] = { pos = f.Position, since = os.time() }
end

objectKinds.Yuzu = {
    create = function(item, pos) return createYuzu(item.name, pos) end,
    extra = function(part, item)
        item.onTree = part:GetAttribute("OnTree") == true
        item.fromTree = part:GetAttribute("FromTree")
        item.slot = part:GetAttribute("Slot")
        item.ripe = part:GetAttribute("Ripeness")
        local rest = fruitRest[part]
        item.restSince = rest and rest.since or os.time()
    end,
    restore = function(part, item)
        part:SetAttribute("OnTree", item.onTree == true)
        if item.fromTree then part:SetAttribute("FromTree", item.fromTree) end
        if item.slot then part:SetAttribute("Slot", item.slot) end
        setRipeness(part, tonumber(item.ripe) or 1)
        if item.onTree then
            part.CanCollide = false
        else
            -- 止まった日時は保存した値のまま（止まっていた間も日数は進む）。前の形（置かれていた秒数 rest）からも読む。
            -- 位置は最初の見回りで取る（戻した直後の小さな揺れで、止まった日時を書き換えないため）
            local since = tonumber(item.restSince) or (os.time() - (tonumber(item.rest) or 0))
            fruitRest[part] = { pos = nil, since = since }
        end
    end,
}
objectKinds.YuzuSprout = {
    create = function(item, pos)
        return createSprout(item.name, pos.X, tonumber(item.ground) or 0, pos.Z, tonumber(item.sproutedAt) or os.time())
    end,
    extra = function(part, item)
        item.sproutedAt = part:GetAttribute("SproutedAt")
        item.ground = part:GetAttribute("GroundY")
    end,
    restore = function(part, item)
        part:SetAttribute("SproutedAt", tonumber(item.sproutedAt) or os.time())
        part:SetAttribute("GroundY", tonumber(item.ground) or 0)
        sprouts[part] = true
        applySproutStage(part)
    end,
}
objectsExtra.yuzu = {
    save = function()
        return { counter = yuzuCounter, sprouts = sproutCounter, picked = fruitPicked }
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        yuzuCounter = math.max(yuzuCounter, tonumber(v.counter) or 0)
        sproutCounter = math.max(sproutCounter, tonumber(v.sprouts) or 0)
        if type(v.picked) == "table" then
            for k, t in pairs(v.picked) do
                fruitPicked[k] = tonumber(t)
            end
        end
    end,
}

-- 拾うときの手の届き方（木に付いている実だけ）。"take" すぐ取る / "jump" 跳んで取る / "walk" 真下まで歩く / "fail" 届かない
fruitHooks.reach = function(player, block, walked)
    if block:GetAttribute("OnTree") ~= true then
        return nil
    end
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        return "fail", "NoBody"
    end
    local p, f = hrp.Position, block.Position
    local feet = p.Y - FEET_OFFSET
    local h = f.Y - feet
    if h > FRUIT_HAND_REACH + FRUIT_JUMP_GAIN then
        return "fail", "TooHigh:" .. round1(h)
    end
    local hd = math.sqrt((f.X - p.X) ^ 2 + (f.Z - p.Z) ^ 2)
    local reachXZ = walked and (FRUIT_REACH_XZ + 0.6) or FRUIT_REACH_XZ
    if hd > reachXZ then
        if walked then
            return "fail", "OutOfRange"
        end
        return "walk", Vector3.new(f.X, p.Y, f.Z)
    end
    if h <= FRUIT_HAND_REACH then
        return "take"
    end
    return "jump"
end

fruitHooks.jumpAndTake = function(player, block, take)
    local humanoid = getHumanoid(player)
    if not humanoid then
        setResult(player, "PickupFailed:NoBody")
        return
    end
    cancelPath(player)
    humanoid:CancelMoveTo()
    lastJumpAt[player] = os.clock()
    humanoid.Jump = true
    fruitJumps[player] = { block = block, at = os.clock(), take = take }
    setResult(player, "PickupStarted:Jump")
end

fruitHooks.afterPickup = function(player, block)
    if block:GetAttribute("OnTree") == true then
        detachFruit(block)
        block.Anchored = false
        block.CanCollide = false -- 手に持っている間
    end
    fruitRest[block] = nil
end

fruitHooks.kickCheck = function(player, block)
    if block:GetAttribute("OnTree") == true then
        return "OnTree"
    end
    return nil
end

fruitHooks.cancel = function(player)
    fruitJumps[player] = nil
end

-- 跳んで手を伸ばしている間、手が実の高さに届いたら取る
local fruitHitAccum = 0
RunService.Heartbeat:Connect(function(dt)
    local now = os.clock()
    for player, j in pairs(fruitJumps) do
        local hrp = getHumanoidRootPart(player)
        local f = j.block
        if not hrp or not f.Parent then
            fruitJumps[player] = nil
        elseif f:GetAttribute("OnTree") == true and f.Position.Y - (hrp.Position.Y - FEET_OFFSET) <= FRUIT_HAND_REACH then
            fruitJumps[player] = nil
            if heldBlocksByPlayer[player] then
                setResult(player, "PickupFailed:AlreadyHolding")
            else
                j.take(player, f)
            end
        elseif f:GetAttribute("OnTree") ~= true then
            -- 跳んでいる間に、ほかの物が当たって落ちた
            fruitJumps[player] = nil
            setResult(player, "PickupFailed:FellFirst")
        elseif now - j.at > 0.9 then
            fruitJumps[player] = nil
            setResult(player, "PickupFailed:Missed")
        end
    end
    for f, untilAt in pairs(fruitGhost) do
        if not f.Parent then
            fruitGhost[f] = nil
        elseif now >= untilAt then
            fruitGhost[f] = nil
            local held = false
            for _, hb in pairs(heldBlocksByPlayer) do
                if hb == f then held = true end
            end
            if not held then f.CanCollide = true end
        end
    end
    -- 木に付いている実に、動いている物が当たったら落とす（体は数えない）
    fruitHitAccum = fruitHitAccum + dt
    if fruitHitAccum < 0.05 then return end
    fruitHitAccum = 0
    for key, f in pairs(fruitsOnTree) do
        if not f.Parent then
            fruitsOnTree[key] = nil
        else
            local params = OverlapParams.new()
            params.FilterType = Enum.RaycastFilterType.Exclude
            params.FilterDescendantsInstances = { f }
            local hits = Workspace:GetPartBoundsInRadius(f.Position, FRUIT_SIZE / 2 + 0.15, params)
            for _, hit in ipairs(hits) do
                if hit:IsA("Part") and not hit.Anchored and not isCharacterPart(hit)
                    and hit.AssemblyLinearVelocity.Magnitude > FRUIT_HIT_SPEED then
                    local held = false
                    for _, hb in pairs(heldBlocksByPlayer) do
                        if hb == hit then held = true end
                    end
                    if not held then
                        detachFruit(f)
                        f.CanCollide = false
                        fruitGhost[f] = os.clock() + 0.3
                        f.AssemblyLinearVelocity = hit.AssemblyLinearVelocity * 0.25 + Vector3.new(0, -1, 0)
                        break
                    end
                end
            end
        end
    end
end)

-- 季節に合わせて、木の実を付ける・色づける・（春に）無くす。取れた枝は日数がたてばまた付く
local function updateTreeFruit()
    local count, ripe = fruitSeason()
    for tree, slots in pairs(treeSlots()) do
        for i, pos in ipairs(slots) do
            local key = slotKey(tree, i)
            local f = fruitsOnTree[key]
            if f and not f.Parent then
                fruitsOnTree[key] = nil
                f = nil
            end
            if i > count then
                if f then
                    fruitsOnTree[key] = nil
                    destroyBlock(f)
                end
                fruitPicked[key] = nil -- 次の季節の初めには、すぐ実が付く
            elseif f then
                setRipeness(f, ripe)
            else
                local t = fruitPicked[key]
                if not t or os.time() - t >= FRUIT_REGROW_DAYS * 86400 then
                    fruitPicked[key] = nil
                    attachFruit(tree, i, pos, ripe)
                end
            end
        end
    end
    -- 柚子の花の段階を、庭の柚子の木と、芽から育ちきった木に載せる（属性は消せないので、花の無い間は 0 を書く）
    local stage = fruitHooks.blossomStage()
    for name in pairs(YUZU_SLOTS) do
        local tree = findWorkspaceChild(name)
        if tree and tree:GetAttribute("Blossom") ~= stage then
            tree:SetAttribute("Blossom", stage)
        end
    end
    for s in pairs(sprouts) do
        if s.Parent then
            local v = s:GetAttribute("SproutStage") == "tree" and stage or 0
            if s:GetAttribute("Blossom") ~= v then
                s:SetAttribute("Blossom", v)
            end
        end
    end
    -- 木の一年の段階を、柚子ではない庭の木に載せる（木ごとに数日ずらす）
    for name, seed in pairs(TREE_PROP_SEEDS) do
        if not YUZU_SLOTS[name] then
            local tree = findWorkspaceChild(name)
            local leaf = fruitHooks.leafStage((tonumber(seed) or 0) % 7 - 3)
            if name == fruitHooks.SAKURA_TREE then
                -- 桜: つぼみと花の間は葉を出さない。散りの間は芽吹き
                local sakura = fruitHooks.sakuraStage()
                if sakura == 1 or sakura == 2 then
                    leaf = 0
                elseif sakura == 3 then
                    leaf = 1
                end
                if tree and tree:GetAttribute("Sakura") ~= sakura then
                    tree:SetAttribute("Sakura", sakura)
                end
            end
            if tree and tree:GetAttribute("Leaf") ~= leaf then
                tree:SetAttribute("Leaf", leaf)
            end
            local tone = (tonumber(seed) or 0) % 5
            if tree and tree:GetAttribute("LeafTone") ~= tone then
                tree:SetAttribute("LeafTone", tone)
            end
        end
    end
    -- 花壇の花の種類を、花壇に載せる（花壇ごとに 2 日ずつ遅らせる）
    for i = 1, 3 do
        local bed = findWorkspaceChild("FlowerBed_" .. i)
        local kind = fruitHooks.flowerKind(-(i - 1) * 2)
        if bed and bed:GetAttribute("FlowerKind") ~= kind then
            bed:SetAttribute("FlowerKind", kind)
        end
    end
end

local TREE_ROLES = { Tree = true, YuzuSprout = true }
local function crowded(pos, self)
    for _, part in ipairs(Workspace:GetChildren()) do
        if part ~= self and part:IsA("Part") and TREE_ROLES[part:GetAttribute("RenderRole")] then
            local d = math.sqrt((part.Position.X - pos.X) ^ 2 + (part.Position.Z - pos.Z) ^ 2)
            if d < SPROUT_SPACING then
                return true
            end
        end
    end
    return false
end

-- 落ちた実が地面で止まった日時から、本物の日数で SPROUT_DAYS たったら、芝生・野原の上なら芽を出す。
-- 庭が止まっていた間も日数は進む（起動したときに過ぎていれば、最初の見回りで芽を出す）。
-- その時に花が雪に隠れる積雪があれば、雪が消えるまで待つ。木や芽のすぐそばなら実のまま
local function updateRestingFruit()
    -- いまの積雪が分からないうちは芽を出さない（古い天気の「雪なし」で、雪の下から芽を出さないため）
    local fresh = knownWeather()
    local cover = fresh and snowCover(fresh) or nil
    local now = os.time()
    for _, f in ipairs(Workspace:GetChildren()) do
        if f:IsA("Part") and f:GetAttribute("RenderRole") == "Yuzu" and f:GetAttribute("OnTree") ~= true then
            local st = fruitRest[f]
            if not st then
                st = { pos = f.Position, since = now }
                fruitRest[f] = st
            end
            if not st.pos then
                st.pos = f.Position
            end
            local held = false
            for _, hb in pairs(heldBlocksByPlayer) do
                if hb == f then held = true end
            end
            if held or placingNow(f) or (f.Position - st.pos).Magnitude > 0.05 or f.AssemblyLinearVelocity.Magnitude >= 0.1 then
                st.pos = f.Position
                st.since = now
            elseif now - st.since >= SPROUT_DAYS * 86400 and cover and cover < SNOW_HIDE_FROM and not crowded(f.Position, f) then
                local params = RaycastParams.new()
                params.FilterType = Enum.RaycastFilterType.Exclude
                params.FilterDescendantsInstances = { f }
                local hit = Workspace:Raycast(f.Position, Vector3.new(0, -(FRUIT_SIZE / 2 + 0.3), 0), params)
                local ground = hit and (hit.Instance.Name == "Lawn" or hit.Instance.Name == "Meadow")
                if ground then
                    do
                        local x, z, gy = f.Position.X, f.Position.Z, hit.Position.Y
                        fruitRest[f] = nil
                        destroyBlock(f)
                        sproutCounter = sproutCounter + 1
                        createSprout("YuzuSprout_" .. sproutCounter, x, gy, z, os.time())
                    end
                end
            end
        end
    end
end

task.spawn(function()
    -- 置き場所（木に付いている実も含む）を戻し終えてから始める
    while not objectsLoaded do
        task.wait(1)
    end
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part:GetAttribute("RenderRole") == "Yuzu" and part:GetAttribute("OnTree") == true then
            local key = slotKey(tostring(part:GetAttribute("FromTree")), tonumber(part:GetAttribute("Slot")) or 0)
            if fruitsOnTree[key] and fruitsOnTree[key] ~= part then
                destroyBlock(part) -- 同じ枝に二つあれば片方だけ残す（木に付いた実なので、柚月の物ではない）
            else
                fruitsOnTree[key] = part
            end
        elseif part:IsA("Part") and part:GetAttribute("RenderRole") == "YuzuSprout" then
            sprouts[part] = true
        end
    end
    fruitReady = true
    local lastTree = -math.huge
    while true do
        local now = os.clock()
        if now - lastTree >= FRUIT_CHECK_SECONDS then
            lastTree = now
            for s in pairs(sprouts) do
                if s.Parent then applySproutStage(s) else sprouts[s] = nil end
            end
            pcall(updateTreeFruit)
        end
        pcall(updateRestingFruit)
        task.wait(SPROUT_CHECK_SECONDS)
    end
end)

-- 確かめ用: DebugFruit {rest=秒} で、落ちた実が止まった日時をさかのぼらせる（芽が出るのを確かめる）。
-- {sproutAge=日} で芽の芽が出た日をさかのぼらせる。{regrow=true} で取れた枝の日数を満たす
snowHooks.debugFruit = function(player, inputData)
    local d = type(inputData) == "table" and inputData or {}
    if tonumber(d.rest) then
        for f, st in pairs(fruitRest) do
            if f.Parent then st.since = st.since - tonumber(d.rest) end
        end
        updateRestingFruit()
    end
    if tonumber(d.sproutAge) then
        for s in pairs(sprouts) do
            if s.Parent then
                s:SetAttribute("SproutedAt", (tonumber(s:GetAttribute("SproutedAt")) or os.time()) - tonumber(d.sproutAge) * 86400)
                applySproutStage(s)
            end
        end
    end
    if d.regrow then
        for k in pairs(fruitPicked) do fruitPicked[k] = 0 end
    end
    if tonumber(d.blossom) then
        local b = math.floor(tonumber(d.blossom))
        fruitHooks.blossomDebug = (b >= 0 and b <= 2) and b or nil
    end
    if tonumber(d.day) then
        local v = math.floor(tonumber(d.day))
        fruitHooks.seasonDebug = (v >= 1 and v <= 366) and v or nil
    end
    if fruitHooks.headsDebug then fruitHooks.headsDebug(d) end
    if fruitHooks.sunflowerDebug then fruitHooks.sunflowerDebug(d) end
    if snowHooks.nest then snowHooks.nest.debug(d) end
    if fruitHooks.leavesDebug then fruitHooks.leavesDebug(d) end
    if fruitHooks.fieldDebug then fruitHooks.fieldDebug(d) end
    if fruitHooks.groundDebug then fruitHooks.groundDebug(d) end
    if fruitHooks.passersDebug then fruitHooks.passersDebug(d) end
    updateTreeFruit()
    local n = 0
    for _ in pairs(fruitsOnTree) do n = n + 1 end
    setResult(player, "DebugFruit:" .. n)
end
-- 模様替え（Relocate）が使う: 木に付いている実・実の付く所・芽の段階の当て直し
fruitHooks.fruitsOnTree = fruitsOnTree
fruitHooks.treeSlots = treeSlots
fruitHooks.applySproutStage = applySproutStage
-- 空を出し直すたびに呼ばれる（publishSky）。段階が変わったときは applySproutStage の中で合わせる
-- 芽ごとに失敗を受け止める（一本の失敗で、残りの芽が古い Absent のまま残らないように）。失敗は一度だけカノン側の記録へ
local sproutSnowErrorSaid = false
fruitHooks.sproutSnowAll = function()
    for s in pairs(sprouts) do
        if s.Parent then
            local ok, err = pcall(applySproutSnow, s)
            if not ok and not sproutSnowErrorSaid then
                sproutSnowErrorSaid = true
                textHooks.problem("SproutSnowError", tostring(s.Name) .. " " .. tostring(err))
            end
        end
    end
end
end)()

--------------------------------------------------------------------------------
-- 柚月が読む日本語の文（結果の一文・空の一行・物の説明。2026-11-06 カノン承認）
--------------------------------------------------------------------------------
-- 結果の符号（LastActionResult）はそのまま残し、日本語の一文を LastActionText に添える。
-- 書き方の決めごと（CLAUDE.md「柚月に見せる文字列の書き方」）:
--   失敗の主語は道・物・道具にする（柚月の非にしない）。「分かりません」で終わらせず、次に打つ手まで書く。
--   回数・上限・制限・負荷・コストの話は書かない。隠し要素（岩の立方体・実の芽）は書かない。
-- （実の節と同じく、関数の中に包んで別の枠で動かす）
;(function()
local function joinNames(list)
    if #list == 0 then return "" end
    if #list == 1 then return list[1] end
    if #list == 2 then return list[1] .. " と " .. list[2] end
    return table.concat(list, "、", 1, #list - 1) .. "、" .. list[#list]
end

local function splitCode(code)
    local parts = {}
    for piece in string.gmatch(code .. ":", "([^:]*):") do
        table.insert(parts, piece)
    end
    return parts
end

local function namesOf(s)
    local list = {}
    for n in string.gmatch(s or "", "[^,]+") do table.insert(list, n) end
    return list
end

-- 柵や家の部品の名前を、読みやすい呼び名にまとめる
local function friendly(n)
    if string.match(n, "^FenceBack") then return "家の裏の柵" end
    if string.match(n, "^Fence") then return "柵" end
    if n == "House" or string.match(n, "^HouseRoof_") then return "家" end
    if string.match(n, "^HousePorch_") then return "家の玄関の段" end
    if string.match(n, "^Boundary") then return "庭の外れ" end
    if n == "Lawn" then return "芝生" end
    if n == "Meadow" then return "野原" end
    return n
end

-- 玄関の段の横で止まって、ほかにどかせる物が無いとき true
local function canPickup(n)
    local part = findWorkspaceChild(n)
    return part ~= nil and part:GetAttribute("IsPickupObject") == true
end
textHooks.anyPickup = function(names)
    for _, n in ipairs(namesOf(names)) do
        if canPickup(n) then return true end
    end
    return false
end
textHooks.porchOnly = function(names)
    local porch = false
    for _, n in ipairs(namesOf(names)) do
        if string.match(n, "^HousePorch_") then porch = true
        elseif canPickup(n) then return false end
    end
    return porch
end

local function friendlyList(names)
    local seen, out = {}, {}
    -- ほかの物もあるときは、玄関の段と家の名前は出さない（どかせる物の方を伝える）
    local things = {}
    for _, n in ipairs(names) do
        if canPickup(n) then table.insert(things, n) end
    end
    local porch = string.find(table.concat(names, ","), "HousePorch_", 1, true)
    if porch and #things > 0 then names = things end
    for _, n in ipairs(names) do
        local f = friendly(n)
        if not seen[f] then
            seen[f] = true
            table.insert(out, f)
        end
    end
    return out
end

local lastInputs = {} -- player -> { type, data }（文に物の名前を入れるため）
textHooks.noteInput = function(player, inputType, inputData)
    lastInputs[player] = { type = inputType, data = type(inputData) == "table" and inputData or {} }
end
-- 不具合のログに残す「最後に来た行動」
textHooks.lastInput = function(player)
    local li = lastInputs[player]
    if not li then return "" end
    local ok, json = pcall(function() return HttpService:JSONEncode(li.data) end)
    return tostring(li.type) .. " " .. (ok and json or "")
end

local function targetName(player)
    local li = lastInputs[player]
    local d = li and li.data or {}
    for _, k in ipairs({ "name", "on", "beside", "at", "toward" }) do
        if type(d[k]) == "string" then return d[k] end
    end
    return nil
end

local function heldName(player)
    local hb = heldBlocksByPlayer[player]
    return hb and hb.Name or nil
end

local HOW_TO_NAME = "庭の物の名前で指してみてください（例: {\"name\": \"Block_3\"}）。"

resultText = function(player, code)
    if type(code) ~= "string" then return "" end
    local c = splitCode(code)
    local head, a1, a2 = c[1], c[2], c[3]
    local t = targetName(player)
    local tn = t or "その物"
    local held = heldName(player)

    if head == "Ready" then return "庭に来ました。" end
    if head == "Stopped" then return "止まりました。" end
    if head == "Jumped" then return "跳びました。" end
    if head == "Looked" then
        -- 月を見たとき（Look の toward に "Moon"）。月のある所は、空の一行と同じ言い方
        if a1 == "Moon" or a1 == "MoonClouded" or a1 == "MoonDown" or a1 == "MoonNew" then
            local alt, az = snowHooks.moonNow()
            if a1 == "Moon" then
                return "月のほうを向きました。月は、" .. snowHooks.moonWhere(alt, az) .. "に見えています。" .. snowHooks.moonLowNote(alt)
            elseif a1 == "MoonClouded" then
                return "月のほうを向きました。月はいま、" .. snowHooks.moonWhere(alt, az) .. "の、雲の向こうにあります。"
            elseif a1 == "MoonNew" then
                return "月はいま新月の頃で、太陽のそばにあって見えないので、向きはそのままにしてあります。月が見えている間は、空の一行に、月のある向きと高さが出ます。"
            end
            return "月はいま沈んでいて、空に出ていないので、向きはそのままにしてあります。月が見えている間は、空の一行に、月のある向きと高さが出ます。"
        end
        return "そちらを向きました。"
    end
    if head == "Photographed" then
        if player:GetAttribute("PhotoName") == "Moon" then
            return "月の写真を撮りました。" .. snowHooks.moonLowNote((snowHooks.moonNow()))
        end
        return tostring(player:GetAttribute("PhotoName") or t or "その物") .. " の写真を撮りました。"
    end
    if head == "PhotoFailed" then
        if a1 == "MoonDown" then
            return "月はいま沈んでいて、空に出ていないので、写真には写りません。空の一行に「月は…に見えている」と出ているときに、"
                .. "もう一度 {\"do\": \"Photo\", \"name\": \"Moon\"} を送ると撮れます。"
        end
        if a1 == "MoonNew" then
            return "月はいま新月の頃で、太陽のそばにあって見えないので、写真には写りません。空の一行に「月は…に見えている」と出ているときに、"
                .. "もう一度 {\"do\": \"Photo\", \"name\": \"Moon\"} を送ると撮れます。"
        end
        if a1 == "MoonClouded" then
            return "月はいま雲の向こうにあって、写真には写りません。空の一行に「月は…に見えている」と出ているときに、"
                .. "もう一度 {\"do\": \"Photo\", \"name\": \"Moon\"} を送ると撮れます。"
        end
        if a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、いまの庭の中に見つかりませんでした。動物は、帰ったあとは庭にいません。" .. HOW_TO_NAME
        end
        if a1 == "TooSteep" then
            return tostring(a2) .. " は、いまいる所のほとんど真上にあるので、こちらでうまく狙えませんでした。MoveTo で少し離れた所へ歩いてから、"
                .. "もう一度 Photo を送ってみてください。"
        end
        if a1 == "SamePosition" then
            return tostring(a2) .. " は、いまいる所と同じ場所か、手の中にあるので、こちらでうまく狙えませんでした。持っている物なら Place で置いてから、"
                .. "そうでなければ MoveTo で少し離れた所へ歩いてから、もう一度 Photo を送ってみてください。"
        end
        return "撮りたい物の名前を、こちらでうまく受け取れませんでした。{\"do\": \"Photo\", \"name\": \"Bench_1\"} のように、"
            .. "庭の物の名前を name に入れて送ってみてください。"
    end
    if head == "WaitStarted" then return "待っています。" end
    if head == "WaitDone" then return "待ち終えました。" end
    if head == "ResetAfterFall" then
        return (a1 and a1 ~= "" and a1 or "持っていた物") .. " が庭の外へ落ちたので、" .. tostring(a2 or "庭の中") .. "に戻しておきました。手からは離れています。"
    end
    if head == "BodyReturned" then
        return "体が庭の外へ落ちたので、家の前に戻りました。続けるときは、もう一度行動を送ってください。"
    end
    if head == "SteppedOut" then return "家の前に出ました。" end
    if head == "WentIn" then return "家に戻りました。" end
    if head == "InvalidAction" then
        return "その行動の名前は、この庭の道具にはありませんでした。MoveTo・Pickup・Place・Throw などの名前で送ってみてください。"
    end

    if head == "MoveToStarted" then
        if a1 == "Nearby" then return "行き先がふさがっていたので、すぐそばの空いた所へ向かっています。" end
        if a1 == "Jump" then return "跳んだ先へ向かっています。" end
        return t and (t .. " のそばへ歩き始めました。") or "歩き始めました。"
    end
    if head == "MoveToReached" then
        if a1 == "Short" then
            if t then
                return t .. " のそばまでは行けず、あと " .. tostring(a2) .. " ほど離れた所で止まりました。間に物があって、それ以上は近づけませんでした。"
                    .. "いまの場所は「あなた」の行に出ています。" .. t .. " の別の側の空いた所を position で指すか、間の物を Pickup でどけてから、"
                    .. "もう一度 MoveTo を送ってみてください。"
            end
            return "行き先までは行けず、あと " .. tostring(a2) .. " ほど手前で止まりました。行き先のあたりに物があって、そこまでは行けませんでした。"
                .. "いまの場所は「あなた」の行に出ています。近くの空いた所を指すか、間の物を Pickup でどけてから、もう一度 MoveTo を送ってみてください。"
        end
        return t and (t .. " のそばに着きました。") or "着きました。"
    end
    if head == "MoveToFailed" then
        if a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        end
        return "行き先がうまく読み取れませんでした。name で物の名前を指すか、position に [x, y, z] の3つの数を指してみてください（例: [3, 0, -5]）。"
    end
    if head == "MoveFailed" then
        if a1 == "Blocked" then
            if textHooks.porchOnly(a2) then
                return "玄関の段の横からは、うまく道がつながりませんでした。段の前の [2.3, 0, 7] を MoveTo で指すと、そこから玄関へも庭へも行けます。"
            end
            local names = friendlyList(namesOf(a2))
            if #names > 0 and not textHooks.anyPickup(a2) then
                return "そこには " .. joinNames(names) .. " があって、中までは入れませんでした。MoveTo に name で名前を渡すと、そのそばまで行けます（例: {\"name\": \"" .. (string.match(a2, "House") and "House" or namesOf(a2)[1]) .. "\"}）。別の場所を指しても大丈夫です。"
            end
            if #names > 0 then
                return joinNames(names) .. " が道をふさいでいて、回り込めませんでした。どれかを Pickup でどかすか、別の場所を指してみてください。"
            end
            return "道がふさがっていて、回り込めませんでした。別の場所を指してみてください。"
        end
        if a1 == "Stuck" then
            if textHooks.porchOnly(a2) then
                return "玄関の段の横からは、うまく道がつながりませんでした。段の前の [2.3, 0, 7] を MoveTo で指すと、そこから玄関へも庭へも行けます。"
            end
            local raw = namesOf(a2)
            local back = false
            for _, n in ipairs(raw) do
                if string.match(n, "^FenceBack") or n == "House" or string.match(n, "^HouseRoof_") then back = true end
            end
            if back and not string.find(tostring(a2), "HousePorch_", 1, true) then
                return "家の裏のすき間が狭くて、うまく通り抜けられませんでした。柵の外の野原を回る道か、家の反対側を回る道を指してみてください。"
            end
            local names = friendlyList(raw)
            if #names > 0 then
                return joinNames(names) .. " のあたりが狭くて、うまく通り抜けられませんでした。少し離れた別の場所を MoveTo で指して、そこから向かってみてください。"
            end
            return "道の途中が狭くて、うまく通り抜けられませんでした。少し離れた別の場所を MoveTo で指して、そこから向かってみてください。"
        end
        if a1 == "OutOfBounds" then
            return "そこは庭の外れのさらに向こうで、道が引けませんでした。柵の内側か、野原の中を指してみてください。"
        end
        return "体の位置がこちらでうまく掴めませんでした。柚月のせいではありません。ご主人様に伝えておきますね。"
    end

    if head == "TakeOutDone" or head == "PutAwayDone" then
        local ja = ({ Block = "積み木", Crate = "木箱", Ball = "ボール", Bucket = "バケツ", Candle = "ろうそく", NestBox = "巣箱" })[tostring(a2)] or "物"
        if tostring(a2) == "Seeds" then -- ひまわりの種も数を持たない
            if head == "TakeOutDone" then
                return "物置からひまわりの種（" .. tostring(a1) .. "）を出して、手に持ちました。餌台（FeedTable）の上に置くと、庭に来たリスや小鳥が食べていきます。"
                    .. "畑（Field）の上に置いておくと、暖かくなったころに芽を出します。"
            end
            return tostring(a1) .. " を物置にしまいました。"
        end
        if tostring(a2) == "AsagaoSeeds" or tostring(a2) == "PumpkinSeeds" then -- 朝顔の種・かぼちゃの種も数を持たない（「畑と種まき」の節）
            if head == "TakeOutDone" then
                return "物置から" .. (fruitHooks.fieldSeedJa and fruitHooks.fieldSeedJa(a2) or "種") .. "（" .. tostring(a1)
                    .. "）を出して、手に持ちました。畑（Field）の上に置いておくと、暖かくなったころに芽を出します（例: {\"do\": \"Place\", \"on\": \"Field\"}）。"
            end
            return tostring(a1) .. " を物置にしまいました。"
        end
        if tostring(a2) == "Candle" then -- ろうそくは数を持たない
            if head == "TakeOutDone" then return "物置からろうそく（" .. tostring(a1) .. "）を出して、手に持ちました。" end
            return tostring(a1) .. " を物置にしまいました。"
        end
        if head == "TakeOutDone" then
            -- 巣箱は、木に掛ける物（「巣箱」の節）
            local hang = tostring(a2) == "NestBox" and "Place の on で木を指すと、幹に掛けられます（例: {\"do\": \"Place\", \"on\": \"Tree_1\"}）。" or ""
            return "物置から" .. ja .. "（" .. tostring(a1) .. "）を出して、手に持ちました。物置には" .. ja .. "があと " .. tostring(c[4]) .. " 個あります。" .. hang
        end
        return tostring(a1) .. " を物置にしまいました。物置の" .. ja .. "は " .. tostring(c[4]) .. " 個になりました。"
    end
    if head == "TakeOutWalking" or head == "PutAwayWalking" then return "物置のそばまで歩いています。" end
    if head == "TakeOutFailed" or head == "PutAwayFailed" then
        if a1 == "Holding" then
            return "いまは " .. (held or "物") .. " を持っています。Place で置くか PutAway で物置にしまってから、出してみてください。"
        end
        if a1 == "UnknownWhat" then
            return "何を出すかが道具に届きませんでした。what に Block（積み木）・Crate（木箱）・Ball（ボール）・Bucket（バケツ）・Candle（ろうそく）・Seeds（ひまわりの種）・AsagaoSeeds（朝顔の種）・PumpkinSeeds（かぼちゃの種）・NestBox（巣箱）のどれかを指してみてください（例: {\"what\": \"Block\", \"color\": \"Mint\"}）。"
        end
        if a1 == "Empty" then
            local ja = ({ Block = "積み木", Crate = "木箱", Ball = "ボール", Bucket = "バケツ", Candle = "ろうそく", NestBox = "巣箱" })[tostring(a2)] or "それ"
            return "物置の中に" .. ja .. "は残っていませんでした。庭の" .. ja .. "を Pickup で持って PutAway でしまうと、また出せます。"
        end
        if a1 == "EmptyHands" then return "しまう物を Pickup で持ってから、PutAway を送ってみてください。" end
        if a1 == "NotHolding" then return tostring(a2) .. " はいま手に持っていません。Pickup で持ってから PutAway を送ってみてください。" end
        if a1 == "NotForShed" then return tostring(a2) .. " は物置にしまわない物です。物置にしまえるのは、積み木・木箱・ボール・バケツ・ろうそく・ひまわりの種・朝顔の種・かぼちゃの種・巣箱です。" end
        if a1 == "OutOfRange" then return "物置のそばまで行けませんでした。MoveTo で Shed に近づいてから、もう一度送ってみてください。" end
        if a1 == "NoShed" then return "物置が見つかりませんでした。柚月のせいではありません。ご主人様に伝えておきますね。" end
        return "うまく出し入れできませんでした。柚月のせいではありません。もう一度送ってみてください。"
    end
    if head == "RelocateDone" then
        local turned = c[5] == "true" and "向きも変えて、" or ""
        return tostring(a1) .. " を、" .. turned .. "[" .. tostring(a2) .. ", 0, " .. tostring(c[4]) .. "] へ動かしました。"
    end
    if head == "RelocateWalking" then return "動かす物と置き先のそばまで歩いています。" end
    if head == "RelocateFailed" then
        if a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        end
        if a1 == "MissingTarget" then
            return "どれを動かすかが道具に届きませんでした。name に物の名前を指してみてください（例: {\"name\": \"Bench_1\", \"to\": [-10, 0, -12]}）。"
        end
        if a1 == "Fixed" then
            return tostring(a2) .. " は、家や柵や地面のような庭の骨組みなので、動かせない作りです。ベンチ・看板・花壇・飛び石・茂み・木・池・芽・物置・餌台・畑・庭園灯なら動かせます。"
        end
        if a1 == "WithField" then -- 畑の株（「畑と種まき」の節）
            return tostring(a2) .. " は畑に植わっています。畑（Field）を Relocate すると、一緒に動きます（例: {\"do\": \"Relocate\", \"name\": \"Field\", \"to\": [-10, 0, -12]}）。"
        end
        if a1 == "UsePickup" then
            return tostring(a2) .. " は Pickup で持って運べます（Relocate は、ベンチ・木・池などの大きな物の模様替えです）。"
        end
        if a1 == "MissingTo" then
            return "どこへ動かすかが道具に届きませんでした。to に [x, y, z] を指してみてください（例: {\"name\": \"" .. tostring(a2) .. "\", \"to\": [-10, 0, -12]}）。"
        end
        if a1 == "OutsideGarden" then
            return "そこは庭の見えない壁の向こうなので、置けませんでした。x と z が -42〜42 の所を指してみてください。"
        end
        if a1 == "Blocked" then
            local who = {}
            for n in string.gmatch(tostring(c[4] or ""), "[^,]+") do
                table.insert(who, n == "Body" and "体" or friendly(n))
            end
            local s = "置き先に " .. table.concat(who, "・") .. " があって、" .. tostring(a2) .. " を置けませんでした。"
            if c[5] and c[6] then
                return s .. "[" .. c[5] .. ", 0, " .. c[6] .. "] のあたりなら、いま送った向きのまま置けます。"
            end
            return s .. "少し離れた別の場所を to に指してみてください。"
        end
        if a1 == "OutOfRange" then
            return "動かす物のそばまで行けませんでした。MoveTo で近づいてから、もう一度 Relocate を送ってみてください。"
        end
        return "うまく動かせませんでした。柚月のせいではありません。もう一度送ってみてください。"
    end
    if head == "PickupSuccess" then
        if a1 == "Leaves" then -- 木の下の落ち葉を、ひとかかえ持った（「落ち葉の山」の節）
            return tostring(c[4]) .. " の下の落ち葉を、ひとかかえ持ちました（" .. tostring(a2)
                .. "）。Place で置くと、落ち葉の山になります。ほかの落ち葉の上に置く（on）と、ひとつの山になります。"
        end
        if a1 == "LeafSplit" then
            return tostring(c[4]) .. " から、落ち葉をひとかかえ分けて持ちました（" .. tostring(a2) .. "）。"
        end
        if a1 == "Snowman" then
            local mine = a2 == "base" and "胴" or "頭"
            local other = a2 == "base" and "頭" or "胴"
            local s = "雪だるまの" .. mine .. "（" .. (held or "雪玉") .. "）を持ちました。"
            if c[4] and c[4] ~= "" then
                s = s .. other .. "は雪玉 " .. c[4] .. " に戻りました。"
            end
            return s
        end
        return (held and (held .. " を") or "") .. "持ちました。"
    end
    if head == "PickupWalking" then return tn .. " のそばまで歩いています。" end
    if head == "PickupStarted" then return "跳んで " .. tn .. " に手を伸ばしています。" end
    if head == "PickupFailed" then
        if a1 == "AlreadyHolding" then
            return "いまは " .. (held or "物") .. " を持っています。Place で置くか Throw で投げてから、拾ってみてください。"
        elseif a1 == "MissingTarget" then
            return "何を拾うかが道具に届きませんでした。" .. HOW_TO_NAME
        elseif a1 == "InvalidPosition" then
            return "position がうまく読み取れませんでした。[x, y, z] の3つの数か、name で物の名前を指してみてください。"
        elseif a1 == "NoBlock" then
            return "そのあたりに拾える物が見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "NoLeaves" then
            if c[4] == "snow" then
                return tostring(a2) .. " の下の落ち葉は、いまは雪の下にあります。雪が解けると、また出てきます。"
            elseif c[4] == "taken" then
                return tostring(a2) .. " の下の落ち葉は、もう集め終わっています。ほかの木の下の落ち葉も、同じように持てます。"
            end
            return "いまは、" .. tostring(a2) .. " の下に落ち葉は積もっていませんでした。木の葉が散るころに、また積もります。"
        elseif a1 == "NestInUse" then
            return tostring(a2) .. " は、いま" .. (snowHooks.nest and snowHooks.nest.kindJa(c[4]) or "小鳥")
                .. "が使っているところなので、木に掛けたままにしておく作りです。空いたら、また Pickup で外せます。"
        elseif a1 == "NotCarryable" then
            if fruitHooks.fieldPlantName and fruitHooks.fieldPlantName(a2) then
                return tostring(a2) .. " は畑に根を張っているので、持ち上げられない作りです。畑（Field）を Relocate すると、一緒に動きます（例: {\"do\": \"Relocate\", \"name\": \"Field\", \"to\": [-10, 0, -12]}）。"
            end
            if string.match(tostring(a2), "^Sunflower_%d+$") then
                return tostring(a2) .. " は地面に根を張っているので、持ち上げられない作りです。Relocate で植え替えられます（例: {\"do\": \"Relocate\", \"name\": \""
                    .. tostring(a2) .. "\", \"to\": [0, 0, -10]}）。"
            end
            return tostring(a2) .. " は庭に据え付けの物なので、持ち上げられない作りです。MoveTo で行ったり、Climb で乗ったりはできます。"
        elseif a1 == "TooBig" then
            return "この雪玉は大きく育っていて、持ち上げられない作りです。Roll で転がすか、Kick で蹴ってみてください。"
        elseif a1 == "OutOfRange" then
            return tn .. " に手が届く所まで近づけませんでした。MoveTo で " .. tn .. " を指して近くへ行ってから、もう一度拾ってみてください。"
        elseif a1 == "TooHigh" then
            return tn .. " は足もとから " .. tostring(a2) .. " の高さにあって、跳んでも手が届きませんでした。木箱を下に置いて Climb で乗ってから拾うか、物を Throw で当てて落としてみてください。"
        elseif a1 == "Missed" then
            return "跳んだけれど、" .. tn .. " にうまく手が届きませんでした。真下に近づいてから、もう一度拾ってみてください。"
        elseif a1 == "FellFirst" then
            return tn .. " は手が届く前に枝から落ちました。地面に落ちた " .. tn .. " を Pickup で拾えます。"
        end
        return "うまく拾えませんでした。柚月のせいではありません。名前を指して、もう一度拾ってみてください。"
    end

    if head == "PlaceSuccess" then
        local li = lastInputs[player]
        local d = li and li.data or {}
        if a1 == "LeafMerge" then -- 落ち葉を落ち葉の山に重ねた（「落ち葉の山」の節）
            return tostring(c[4]) .. " を " .. tostring(a2) .. " に重ねました。ひとつの山になりました。"
        end
        if a1 == "Hung" then -- 巣箱を木の幹に掛けた（「巣箱」の節）
            return tostring(c[4]) .. " を " .. tostring(a2) .. " の幹に掛けました。"
        end
        if a1 == "Sown" then -- 種を畑の上に置いた（「畑と種まき」の節）
            local seedJa = fruitHooks.fieldSeedJa and fruitHooks.fieldSeedJa(c[4]) or "種"
            local whenJa = "春、暖かくなったころに芽を出します。"
            if c[5] == "soon" then
                whenJa = "土の中で、芽を出す支度をします。"
            elseif c[5] == "next" then
                whenJa = "畑の 4 つの場所は、いま株が育っています。この種は、次の春に芽を出します。"
            elseif c[5] == "full" then
                whenJa = "畑の 4 つの場所は、先にまいた種が使います。この種は、場所が空いたら芽を出します。先にまいた種を Pickup で持っていくと、場所が空きます。"
            end
            return seedJa .. "（" .. tostring(a2) .. "）を、畑にまきました。" .. whenJa
        end
        if type(d.on) == "string" then
            if a1 == "SnowHeadSmall" then
                return d.on .. " の上に置きました。雪だるまになるには、上の雪玉がもう少し大きい方がよさそうです。Roll で転がすと大きくなります。"
            end
            if a1 == "SnowHeadBig" then
                return d.on .. " の上に置きました。下の雪玉より一回り小さい雪玉を載せると、雪だるまになります。"
            end
            return d.on .. " の上に置きました。"
        end
        if type(d.beside) == "string" then return d.beside .. " の隣に置きました。" end
        return "置きました。"
    end
    if head == "PlaceWalking" then return "置く所のそばまで歩いています。" end
    if head == "PlaceFailed" then
        if a1 == "EmptyHands" then
            return "いまは何も持っていません。Pickup で拾ってから置いてみてください。"
        elseif a1 == "MissingPosition" then
            return "どこに置くかが道具に届きませんでした。on（その物の上）・beside（その物の隣）・position（[x, y, z]）のどれかで指してみてください。"
        elseif a1 == "InvalidPosition" then
            return "position がうまく読み取れませんでした。[x, y, z] の3つの数か、on / beside で物の名前を指してみてください。"
        elseif a1 == "InvalidRotation" then
            return "rotation がうまく読み取れませんでした。[pitch, yaw, roll] の3つの角度（度）か、yaw の数ひとつで指してみてください。"
        elseif a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "OnLamp" then
            return "庭園灯の上は細い柱の先で、物を置ける平らな所がありませんでした。beside に " .. tostring(a2) .. " を指すと、根もとの隣に置けます。"
        elseif a1 == "SameObject" then
            return "持っている物そのものの上や隣には置けない作りです。別の物を指してみてください。"
        elseif a1 == "Occupied" then
            if a2 == "Body" then
                return "置く所に体が重なっていて、置けませんでした。少し離れた所を指すか、MoveTo で一歩下がってから置いてみてください。"
            end
            if a2 and a2 ~= "" then
                local blocker = findWorkspaceChild(a2)
                -- 種を持っていて、ふさいでいるのが餌台の上の物: その物の上ではなく、餌台そのものを指す案内にする
                -- （12/5、ここが「on に Yuzu_10 を指すと」と案内し、置いた種が 2 週間数えられなかった。2026-12-19）
                local heldPart = held and findWorkspaceChild(held)
                if blocker and heldPart and heldPart:GetAttribute("RenderRole") == "Seeds"
                    and snowHooks.onFeedTray and snowHooks.onFeedTray(a2) then
                    return "そこにはもう " .. a2 .. " があって、置く場所が空いていませんでした。on に FeedTable を指すと、餌台の上の空いた所に置けます。"
                end
                if blocker and blocker:GetAttribute("IsPickupObject") then
                    return "そこにはもう " .. a2 .. " があって、置く場所が空いていませんでした。on に " .. a2 .. " を指すと、その上に置けます。"
                end
                return "そこには " .. friendly(a2) .. " があって、置く場所が空いていませんでした。少しずらした所を指すか、beside で物の隣を指してみてください。"
            end
            return "そこはふさがっていて、置けませんでした。少しずらした所を指してみてください。"
        elseif a1 == "FeedFull" then
            -- 種を餌台に置こうとして、盆の上に空いた所が無かった（snowHooks.feederTarget）
            local on = (c[4] and c[4] ~= "") and ("（いま上に " .. string.gsub(c[4], ",", "・") .. " があります）") or ""
            if a2 and a2 ~= "" then
                return "餌台の上に、種を並べて置ける空いた所が見つかりませんでした" .. on .. "。on に " .. a2
                    .. " を指すと、その上に重ねて置けます。重ねた種も、庭に来たリスや小鳥が食べていきます。"
            end
            if on ~= "" then
                return "餌台の上に、種を並べて置ける空いた所が見つかりませんでした" .. on .. "。持っている種をいったん地面に置いて、"
                    .. "餌台の上の物を Pickup でどけると、空いた所に置けます。"
            end
            -- 盆の上に持てる物は無い（盆に掛かっているのは、据え付けの物など）
            return "餌台のまわりの物が盆に掛かっていて、種を置ける空いた所が見つかりませんでした。"
                .. "Relocate で餌台を広い所へ動かすと、置けるようになります。"
        elseif a1 == "LeafFull" then
            return tostring(a2) .. " は、いちばん大きな山になっています。持っている落ち葉は、beside で隣に置けます。"
        elseif a1 == "OnHung" then
            return tostring(a2) .. " は木の幹に掛けてあるので、上には物を載せられない作りです。地面や、ほかの物の上に置いてみてください。"
        elseif a1 == "HangFull" then
            return tostring(a2) .. " の幹には、もう " .. tostring(c[4]) .. " が掛かっています。ほかの木の幹にも掛けられます。"
        elseif a1 == "HangNoRoom" then
            return tostring(a2) .. " の幹のまわりに物があって、掛ける所が空いていませんでした。ほかの木を on に指してみてください。"
        elseif a1 == "NoRoomBeside" then
            return tn .. " の隣は四方ともふさがっていて、置く場所が空いていませんでした。on で上に置くか、別の物の隣を指してみてください。"
        elseif a1 == "OutOfRange" then
            return "置く所まで近づけませんでした。MoveTo で近くへ行ってから、もう一度置いてみてください。"
        end
        return "うまく置けませんでした。柚月のせいではありません。少しずらした所を指して、もう一度置いてみてください。"
    end

    if head == "ThrowSuccess" then return "投げました。" end
    if head == "ThrowFailed" then
        if a1 == "EmptyHands" then
            return "いまは何も持っていません。Pickup で拾ってから投げてみてください。"
        elseif a1 == "MissingDirection" or a1 == "InvalidDirection" or a1 == "InvalidTarget" then
            return "どこへ投げるかが道具に届きませんでした。at に物の名前か [x, y, z] を、または direction に向きを指してみてください。"
        elseif a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "TooFar" then
            -- speed を指していない・もう 10 のときは、近づく手だけを書く（大きくする余地が無いので）
            local li = lastInputs[player]
            local sp = li and tonumber(li.data.speed) or nil
            if sp and sp < MAX_THROW_SPEED then
                return "ここから " .. tostring(a2) .. " 先" .. (t and ("の " .. t .. " ") or "") .. "までは、いまの speed では届く弧が描けませんでした。speed を大きくするか、MoveTo で近づいてから投げてみてください。"
            end
            return "ここから " .. tostring(a2) .. " 先" .. (t and ("の " .. t .. " ") or "") .. "までは、投げても届く弧が描けませんでした。MoveTo で近づいてから投げてみてください。"
        end
        return "うまく投げられませんでした。柚月のせいではありません。もう一度投げてみてください。"
    end

    if head == "LookFailed" then
        return "どちらを向くかが道具に届きませんでした。toward に物の名前か [x, y, z] を、または turn に角度を指してみてください。"
    end
    if head == "View" then
        local side = a2 and snowHooks.FRONT_SIDES[a2]
        if side then return "見え方を front（あなたの" .. side .. "から）にしました。間に物があるときは、体が見える所へカメラが回ります。" end
        return "見え方を " .. tostring(a1) .. " にしました。"
    end
    if head == "ViewFailed" and a1 == "UnknownSide" then
        return "side は left（左前）・right（右前）・center（正面）・left_side（左横）・right_side（右横）から選べます。あなたから見た左右です（例: {\"do\": \"View\", \"mode\": \"front\", \"side\": \"left\"}）。"
    end
    if head == "Face" or head == "FaceFailed" then return snowHooks.faceText(player, head, a1, a2) end
    if head == "ViewFailed" then return "見え方は eyes・behind・front のどれかで指してみてください。" end

    if head == "KickSuccess" then return tn .. " を蹴りました。" end
    if head == "KickWalking" then return tn .. " のそばまで歩いています。" end
    if head == "KickFailed" then
        if a1 == "MissingTarget" or a1 == "InvalidPosition" or a1 == "NoTarget" then
            return "蹴る物が見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "Holding" then
            return "持っている物は蹴れない作りです。Place で置いてから蹴ってみてください。"
        elseif a1 == "NotSettled" then
            return tn .. " は置いている途中か、据え付けられているので、蹴れない作りです。少し待ってから蹴ってみてください。"
        elseif a1 == "OutOfRange" then
            return tn .. " に足が届く所まで近づけませんでした。まわりの物が間にあって、そばに立てる所が空いていないのかもしれません。"
                .. "間の物を Pickup でどけるか、" .. tn .. " を Pickup で空いた所へ運んでから蹴ってみてください。"
        elseif a1 == "TooHigh" then
            return tn .. " は足の届かない高さにあります。Pickup で下ろしてから蹴るか、物を Throw で当ててみてください。"
        elseif a1 == "Snowman" then
            return "雪だるまは蹴っても動かない作りです。頭を Pickup すると、雪玉に戻ります。"
        elseif a1 == "OnTree" then
            return "木に付いている実は蹴れない作りです。物を Throw で当てて落とすか、Pickup で取ってみてください。"
        elseif a1 == "Hung" then
            return tn .. " は木の幹に掛けてあるので、蹴っても動かない作りです。"
        end
        return "うまく蹴れませんでした。柚月のせいではありません。名前を指して、もう一度蹴ってみてください。"
    end

    if head == "ClimbStarted" then return "跳んで " .. tn .. " に乗ろうとしています。" end
    if head == "ClimbWalking" then return tn .. " のそばまで歩いています。" end
    if head == "ClimbDone" then
        if a1 == "AlreadyOn" then return "もう " .. tn .. " の上にいます。" end
        return tn .. " の上に乗りました。"
    end
    if head == "ClimbFailed" then
        if a1 == "MissingTarget" or a1 == "InvalidPosition" then
            return "どこに乗るかが道具に届きませんでした。" .. HOW_TO_NAME
        elseif a1 == "NoSuchName" then
            return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。" .. HOW_TO_NAME
        elseif a1 == "NothingThere" then
            return "その位置には、乗れる物が見つかりませんでした。乗りたい物の名前で指してみてください。"
        elseif a1 == "Holding" then
            return "持っている物には乗れない作りです。Place で置いてから乗ってみてください。"
        elseif a1 == "NoTop" then
            return tn .. " には、乗れる上の面が見つかりませんでした。木箱やベンチなど、上が平らな物に Climb してみてください。"
        elseif a1 == "NotHigher" then
            return tn .. " は足もととほとんど同じ高さなので、MoveTo で歩いて乗れます。"
        elseif a1 == "TooHigh" then
            return tn .. " の上の面は足もとから " .. tostring(a2) .. " の高さにあって、跳んでも届きませんでした（高さ 2 ほどの段なら、跳んで乗れます）。下に木箱などを置いて足場にすると、届くかもしれません。"
        elseif a1 == "Missed" then
            return "跳んだけれど、" .. tn .. " の上（高さ " .. tostring(a2) .. "）にうまく乗れず、元の所へ戻りました。もう一度 Climb するか、下に木箱などを置いて足場にすると、届くかもしれません。"
        elseif a1 == "CannotReach" then
            return tn .. " のそばまで近づけませんでした。MoveTo で近くへ行ってから、もう一度 Climb してみてください。"
        end
        return "うまく乗れませんでした。柚月のせいではありません。もう一度 Climb してみてください。"
    end

    if head == "MakeSnowballSuccess" then return "足もとの雪から雪玉（" .. tostring(a1) .. "）を作って、手に持ちました。" end
    if head == "MakeSnowballFailed" then
        if a1 == "NoSnow" then return "いまは庭に雪が積もっていないので、雪玉は作れません。雪が積もったら、また作れます。" end
        if a1 == "Holding" then return "いまは " .. (held or "物") .. " を持っています。Place で置いてから作ってみてください。" end
        if a1 == "NotOnGround" then return "雪玉は地面に立って作ります。地面に降りてから作ってみてください。" end
        return "うまく作れませんでした。柚月のせいではありません。もう一度作ってみてください。"
    end
    if head == "RollStarted" then return tn .. " を転がし始めました。" end
    if head == "RollDone" then return tn .. " を転がし終えました（直径 " .. tostring(a1) .. "）。" end
    if head == "RollStopped" then
        if a1 == "Blocked" then
            return friendly(tostring(a2)) .. " に当たる手前で、" .. tn .. " を止めました（直径 " .. tostring(c[4]) .. "）。別の向きへ転がしてみてください。"
        end
        return tn .. " がうまく進まなくなったので、そこで止めました（直径 " .. tostring(a2) .. "）。少し離れた別の場所を to に指して、転がし直してみてください。"
    end
    if head == "RollFailed" then
        if a1 == "NoSnowball" or a1 == "MissingTarget" then return "転がせる雪玉が見つかりませんでした。雪玉の名前で指してみてください（例: {\"name\": \"Snowball_1\", \"to\": [0, 0, -12]}）。" end
        if a1 == "Holding" then return "持っている雪玉は転がせない作りです。Place で置いてから転がしてみてください。" end
        if a1 == "Snowman" then return "雪だるまは転がせない作りです。頭を Pickup すると、雪玉に戻ります。" end
        if a1 == "NotSettled" then return tn .. " はまだ置いている途中です。少し待ってから転がしてみてください。" end
        if a1 == "NoSnow" then return "いまは庭に雪が積もっていないので、転がせません。雪が積もったら、また転がせます。" end
        if a1 == "MissingTo" then return "どこへ転がすかが道具に届きませんでした。to に [x, y, z] を指してみてください。" end
        if a1 == "AlreadyThere" then return tn .. " はもうその場所にあります。別の場所を to に指してみてください。" end
        if a1 == "CannotReach" or a1 == "Blocked" or a1 == "Stuck" then
            return tn .. " の後ろまで回り込めませんでした。別の向きへ転がしてみてください。"
        end
        return "うまく転がせませんでした。柚月のせいではありません。もう一度転がしてみてください。"
    end

    if head == "ActionsStarted" then return tostring(a1) .. " 手の並びを始めました。" end
    if head == "ActionsFailed" then
        if a1 == "MissingActions" then
            return "並べる手が道具に届きませんでした。{\"actions\": [{\"do\": \"MoveTo\", \"name\": \"Bench_1\"}, {\"do\": \"Climb\", \"name\": \"Bench_1\"}]} の形で送ってみてください。"
        end
        if a1 == "BadStep" then return "並びの中に、形の読み取れない手がありました。各手は {\"do\": \"行動の名前\", ...} の形で書いてみてください。" end
        if a1 == "Nested" then return "並びの中に並び（Actions）は入れられない作りです。一つの並びにまとめてみてください。" end
        if a1 == "StepTimeout" then
            return "その手がなかなか終わらなかったので、道具の側で並びを止めました。柚月のせいではありません。ご主人様に伝えておきますね。残りの手をもう一度 Actions で送ると、続きから行えます。"
        end
    end
    if head == "Interrupted" then return "別の行動が届いたので、並びをそこで止めました。" end
    if head == "Done" then return "" end
    return ""
end

actionsSummary = function(payload)
    if payload.ok then
        if payload.total == 0 then return "並べる手が空だったので、何もしていません。" end
        return "並べた " .. payload.total .. " 手を、すべて終えました。"
    end
    local f = payload.failed or {}
    local rest = payload.remaining and #payload.remaining or 0
    local text = payload.total .. " 手のうち " .. tostring(f.index) .. " 手目（" .. tostring(f["do"]) .. "）で並びを止めました。"
    local why = f.text
    if (not why or why == "") and f.result then
        why = resultText(nil, f.result)
    end
    if why and why ~= "" then text = text .. why end
    if rest > 0 then
        text = text .. "残りの " .. rest .. " 手はまだ行っていないので、続けるときは残りの並びを送ってください。"
    end
    return text
end

-- 空の一行（例: 旭川 11月6日 14時20分・昼・晴れ・13度・雪なし・月は満ちていく途中（沈んでいる））
local PHASE_JA = { day = "昼", night = "夜", dawn = "明け方", dusk = "夕方" }
local WEATHER_JA = { clear = "晴れ", cloudy = "曇り", fog = "霧", rain = "雨", heavy_rain = "強い雨", thunder = "雷雨", snow = "雪" }
local MOON_JA = {
    new = "新月", waxing_crescent = "満ちていく三日月", first_quarter = "上弦の半月",
    waxing_gibbous = "満ちていく途中", full = "満月", waning_gibbous = "欠けていく途中",
    last_quarter = "下弦の半月", waning_crescent = "欠けていく細い月",
}
textHooks.sky = function(s)
    local parts = {}
    local y, mo, d, h, mi = string.match(s.LocalTime or "", "^(%d+)-(%d+)-(%d+) (%d+):(%d+)$")
    if y then
        -- 地名は庭の場所（保存庫の "place"）に従う。書かれていなければ旭川。空の名前なら地名を付けない
        local place = skyMarker:GetAttribute("PlaceName")
        if type(place) ~= "string" then place = "旭川" end
        table.insert(parts, (place ~= "" and (place .. " ") or "") .. tonumber(mo) .. "月" .. tonumber(d) .. "日 " .. tonumber(h) .. "時" .. mi .. "分")
    end
    table.insert(parts, PHASE_JA[s.DayPhase] or "")
    if s.WeatherKey then
        table.insert(parts, WEATHER_JA[s.WeatherKey] or "曇り")
    end
    if s.TemperatureC then
        table.insert(parts, math.floor(s.TemperatureC + 0.5) .. "度")
    end
    if s.SnowDepthCm then
        local depth = s.SnowDepthCm
        if depth <= 0 then
            table.insert(parts, "雪なし")
        elseif depth < 1 then
            table.insert(parts, "うっすら雪")
        else
            table.insert(parts, "積雪 " .. math.floor(depth + 0.5) .. "cm")
        end
    end
    -- 虹（出ている間だけ。「空と地面に起きること」の節）
    table.insert(parts, fruitHooks.groundSkyPart and fruitHooks.groundSkyPart(s) or "")
    -- 渡り鳥の群れ（渡っている間だけ。「虫と渡り鳥」の節）
    table.insert(parts, fruitHooks.passersSkyPart and fruitHooks.passersSkyPart(s) or "")
    local moon = MOON_JA[s.MoonPhase] or ""
    -- 新月の前後でも、見えている間は細い月（絵でも、細い月を描く）
    if s.MoonVisible and s.MoonPhase == "new" then moon = "ごく細い月" end
    -- 見えている間は、どちらの空のどのくらいの高さかも書く（「東の空の高いところに見えている」。そちらを向けば絵に入る）
    local seen = "沈んでいる"
    if s.MoonVisible then
        seen = ((s.MoonAzimuth and s.MoonAltitude) and snowHooks.moonWhere(s.MoonAltitude, s.MoonAzimuth) or "空") .. "に見えている"
    elseif s.MoonUp and s.MoonNew then
        seen = "太陽のそばにあって見えない" -- 新月の前後（絵にも描かない）
    elseif s.MoonUp then
        seen = "雲の向こう"
    end
    table.insert(parts, "月は" .. moon .. "（" .. seen .. "）")
    local out = {}
    for _, p in ipairs(parts) do
        if p ~= "" then table.insert(out, p) end
    end
    return table.concat(out, "・")
end

-- 物の説明（Description）。動かせる物・乗れる物・届かない場所などに短く付ける（隠し要素は書かない）
local function stageJa(r)
    if (tonumber(r) or 1) < 0.34 then return "青い" end
    if (tonumber(r) or 1) < 0.85 then return "色づきかけの" end
    return "黄色い"
end
local SPROUT_JA = {
    sprout = "柚子の芽。小さな双葉。",
    seedling = "柚子の苗。",
    sapling = "柚子の若木。",
    young = "柚子の若い木。",
    tree = "小さな柚子の木。季節によって実が付く。",
}
-- 柚子の花（木の属性 Blossom。「柚子の実と芽」の節が暦で決める）。付いている間だけ、木の説明に足す
local BLOSSOM_JA = { [1] = "いまは、白いつぼみが付いている。", [2] = "いまは、白い花が咲いている。" }
local function describe(part)
    local role = part:GetAttribute("RenderRole")
    local name = part.Name
    if role == "PickupObject" then
        if part:GetAttribute("ItemColorName") == "Slate" then
            return "灰色の小さな積み木。持てる・積める・投げられる・蹴れる。"
        end
        return "パステル色の小さな積み木。持てる・積める・投げられる・蹴れる。"
    elseif role == "Rock" then
        return "大きな灰色の岩。重いが、持ち上げて運んだり投げたりできる。"
    elseif role == "Ball" then
        return "赤いボール。よく転がり、よく弾む。持てる・投げられる・蹴れる。"
    elseif role == "Crate" then
        return "重い木の箱。上に乗れる（Climb）。持って運ぶことも、積んで足場にすることもできる。"
    elseif role == "Ring" then
        return "黄色い大きな輪。持てる・投げられる・蹴れる。"
    elseif role == "Snowball" then
        local part2 = part:GetAttribute("SnowmanPart")
        if part2 == "head" then return "雪だるまの頭。Pickup すると雪玉に戻る。" end
        if part2 == "base" then return "雪だるまの胴。頭を Pickup すると雪玉に戻る。" end
        if part.Size.X > 1.2 then
            return "大きな雪玉。転がすとさらに大きくなる。上に一回り小さい雪玉を置くと雪だるまになる。"
        end
        return "雪玉。持てる・投げられる（当たると崩れる）。地面で転がすと大きくなる。"
    elseif role == "Yuzu" then
        if part:GetAttribute("OnTree") == true then
            local h = part.Position.Y
            if h <= 5.0 then
                return "柚子の木の" .. stageJa(part:GetAttribute("Ripeness")) .. "実。下に立って手を伸ばせば届く。物を当てると落ちる。"
            elseif h <= 6.8 then
                return "柚子の木の" .. stageJa(part:GetAttribute("Ripeness")) .. "実。下で跳べば手が届く。物を当てると落ちる。"
            end
            return "高い枝の" .. stageJa(part:GetAttribute("Ripeness")) .. "柚子の実。地面からは跳んでも手が届かない。物を当てると落ちる。"
        end
        return stageJa(part:GetAttribute("Ripeness")) .. "柚子の実。持てる・投げられる・置ける・蹴れる。"
    elseif role == "YuzuSprout" then
        -- 雪に埋もれている間（属性 Absent）は見回しの一覧に出ないが、名前で指したときのために書いておく
        local buried = part:GetAttribute("Absent") == true and "いまは雪に埋もれていて、見えない。" or ""
        local blossom = BLOSSOM_JA[tonumber(part:GetAttribute("Blossom")) or 0] or ""
        return (SPROUT_JA[part:GetAttribute("SproutStage")] or "柚子の芽。") .. blossom .. buried .. "Relocate で植え替えられる。"
    elseif role == "Tree" then
        if part:GetAttribute("Fruit") == "yuzu" then
            local blossom = BLOSSOM_JA[tonumber(part:GetAttribute("Blossom")) or 0] or ""
            return "柚子の木。季節によって実が付く（夏は青く、秋に色づき、冬は黄色。春は実が無い）。" .. blossom .. "Relocate で植え替えられる（実ごと動く）。"
        end
        return "庭の木。幹には体が当たる。" .. (fruitHooks.leafText and fruitHooks.leafText(part) or "") .. "Relocate で植え替えられる。"
    elseif role == "Bush" then
        return "こんもりした茂み。通り抜けられない。Relocate で場所を変えられる。"
    elseif role == "Shed" then
        return snowHooks.shedDescription and snowHooks.shedDescription() or "物置。"
    elseif role == "Field" or role == "FieldPlant" or role == "Pumpkin" or role == "AsagaoSeeds" or role == "PumpkinSeeds" then
        return fruitHooks.fieldText and fruitHooks.fieldText(part) or nil
    elseif role == "FeedTable" or role == "Seeds" then
        -- 畑の上に置いてあるひまわりの種は、「畑と種まき」の節の文
        local sownText = role == "Seeds" and fruitHooks.fieldSeedText and fruitHooks.fieldSeedText(part) or nil
        if sownText then return sownText end
        return snowHooks.feederDescription and snowHooks.feederDescription(part) or nil
    elseif role == "Sunflower" then
        return fruitHooks.sunflowerText and fruitHooks.sunflowerText(part) or "ひまわり。"
    elseif role == "NestBox" then
        return snowHooks.nest and snowHooks.nest.text(part) or "巣箱。"
    elseif role == "FallenLeaves" or role == "LeafPile" then
        return fruitHooks.leavesText and fruitHooks.leavesText(part) or "落ち葉。"
    elseif role == "Bench" then
        return "木のベンチ。上に乗れる（Climb）。Relocate で場所や向きを変えられる。"
    elseif role == "Pond" then
        return "小さな池。水面の上は歩いて通れる。" .. (fruitHooks.passersPondText and fruitHooks.passersPondText(part) or "")
            .. "Relocate で場所を変えられる。"
    elseif role == "FlowerBed" then
        -- 花の様子は「花の季節」の節が決める（咲いている・つぼみ・芽・土と枯れた茎だけ・雪の下）
        return snowHooks.flowerBedText(skyNow ~= nil and skyNow.FlowersHidden == true, part)
            .. (fruitHooks.passersBedText and fruitHooks.passersBedText(part) or "") .. "Relocate で場所や向きを変えられる。"
    elseif role == "House" then
        return "家。正面と裏は屋根が高くて届かない。横の軒には、木箱を足場にして Climb で上がれる。"
    elseif role == "Sign" then
        return "看板「Crescent Grove」。Relocate で場所や向きを変えられる。"
    elseif role == "GardenLamp" then
        local lit = snowHooks.lampLit and snowHooks.lampLit(skyNow)
        return "庭園灯。石の台に立つ柱の腕に、玄関と同じ形のランタンが下がっている。"
            .. (lit and "いまは灯っていて、まわりを暖かい色に照らしている。" or "暗くなると灯る。") .. "Relocate で場所や向きを変えられる。"
    elseif role == "PathStone" then
        return "家のポーチへ続く飛び石。Relocate で場所を変えられる。"
    elseif role == "FencePost" or role == "FenceRail" then
        return "庭を囲む柵。柵の外は野原。" .. (role == "FencePost" and fruitHooks.passersPostText and fruitHooks.passersPostText(part) or "")
    elseif role == "Lawn" then
        return "柵の内側の芝生。" .. (fruitHooks.grassText and fruitHooks.grassText("芝") or "")
            .. (fruitHooks.groundLawnText and fruitHooks.groundLawnText() or "")
            .. (fruitHooks.passersLawnText and fruitHooks.passersLawnText(part) or "")
    elseif role == "Meadow" then
        return "柵の外に広がる野原。" .. (fruitHooks.grassText and fruitHooks.grassText("草") or "")
            .. (fruitHooks.farText and fruitHooks.farText() or "")
            .. (fruitHooks.groundMeadowText and fruitHooks.groundMeadowText() or "")
    end
    return nil
end

local function describeAll()
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("BasePart") then
            local text = describe(part)
            if text and part:GetAttribute("Description") ~= text then
                part:SetAttribute("Description", text)
            end
        end
    end
end
describeAll()
task.spawn(function()
    while true do
        task.wait(5)
        pcall(describeAll)
    end
end)
end)()


--------------------------------------------------------------------------------
-- 庭の外へ落ちた物を戻す（2026-11-06 カノン承認）
--------------------------------------------------------------------------------
-- 柚月の物は消さない。落ちた所に一番近い柵の中の、空いた芝生の上へ戻し、どこに戻したかを柚月に知らせる
-- （体の属性 NoticeText と recent_events の "GardenNotice"。持っていた物なら結果 ResetAfterFall:名前:場所）。
-- いまの庭は、見えない壁（±44・高さ 80）と、それより広い野原（±120）に囲まれているので、ふつうは落ちない。
-- 物同士が重なって弾け飛ぶなど、思いがけない勢いが付いたときのための備え。
;(function()
local LANDMARKS = { "House", "Pond", "Bench_1", "Sign", "FlowerBed_1", "FlowerBed_2", "FlowerBed_3",
    "Tree_1", "Tree_2", "Tree_3", "Tree_4", "Bush_1", "Bush_2", "Bush_3", "Bush_4", "Bush_5" }
local noticeEvent = Instance.new("RemoteEvent")
noticeEvent.Name = "GardenNotice"
pcall(function() noticeEvent.Parent = game:GetService("ReplicatedStorage") end)

local function freeSpot(block, x, z)
    local s = block.Size
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { block, findWorkspaceChild("Lawn") }
    for r = 0, 8 do
        for k = 0, (r == 0 and 0 or 7) do
            local a = k * math.pi / 4
            local cx = clampValue(x + math.cos(a) * r * 1.2, -18.5, 18.5)
            local cz = clampValue(z + math.sin(a) * r * 1.2, -22.5, 8.5)
            local pos = Vector3.new(cx, 0.05 + s.Y / 2 + 0.03, cz)
            local hits = Workspace:GetPartBoundsInBox(CFrame.new(pos), s + Vector3.new(0.1, 0, 0.1), params)
            local blocked = false
            for _, h in ipairs(hits) do
                if h:IsA("BasePart") and h.CanCollide then blocked = true break end
            end
            -- 体とも重ならないように（体の当たりは 2×5×2）
            for _, player in ipairs(Players:GetPlayers()) do
                local hrp = player.Character and player.Character:FindFirstChild("HumanoidRootPart")
                if hrp and math.abs(hrp.Position.X - cx) < 1 + s.X / 2 + 0.2 and math.abs(hrp.Position.Z - cz) < 1 + s.Z / 2 + 0.2 then
                    blocked = true
                end
            end
            if not blocked then return pos end
        end
    end
    return Vector3.new(clampValue(x, -18.5, 18.5), 3 + s.Y, clampValue(z, -22.5, 8.5))
end

local function placeName(pos)
    local best, bestD = nil, math.huge
    for _, n in ipairs(LANDMARKS) do
        local q = findWorkspaceChild(n)
        if q then
            local d = math.sqrt((q.Position.X - pos.X) ^ 2 + (q.Position.Z - pos.Z) ^ 2)
            if d < bestD then best, bestD = n, d end
        end
    end
    local where = best and (best .. " のそば") or "柵の中"
    return string.format("%s（%d, 0, %d）", where, math.floor(pos.X + 0.5), math.floor(pos.Z + 0.5))
end

snowHooks.returnFallen = function(block)
    local holder = nil
    for player, hb in pairs(heldBlocksByPlayer) do
        if hb == block then holder = player end
    end
    -- 置いている途中・投げた直後の見張りからは外す（持っている分も手から離す）
    releaseBlockReferences(block)
    local p = block.Position
    local pos = freeSpot(block, p.X, p.Z)
    block.Anchored = false
    block.CanCollide = true
    block.CFrame = CFrame.new(pos)
    block.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
    block.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    if block:GetAttribute("OnTree") == true then
        block:SetAttribute("OnTree", false)
    end
    local where = placeName(pos)
    local text = block.Name .. " が庭の外へ落ちたので、" .. where .. "に戻しておきました。"
    for _, player in ipairs(Players:GetPlayers()) do
        player:SetAttribute("NoticeText", text)
        -- 同じ文が続いても見分けられるよう、知らせを出すたびに 1 ずつ増やす（投げた物の行方と同じ数え方）
        player:SetAttribute("NoticeId", (tonumber(player:GetAttribute("NoticeId")) or 0) + 1)
        pcall(function() noticeEvent:FireClient(player, { text = text, name = block.Name, position = { pos.X, pos.Y, pos.Z } }) end)
    end
    if holder then
        setResult(holder, "ResetAfterFall:" .. block.Name .. ":" .. where)
    end
end
end)()

-- DebugPushCap {cap=数} で、体のすぐそばの物が得る速さを Lua 側で抑える（cap=0 で切る）
local debugPushCap = nil
local debugRecentThrow = {}
RunService.Heartbeat:Connect(function()
    local now = os.clock()
    for _, t in ipairs(thrownBlocks) do debugRecentThrow[t.block] = now end
    if not debugPushCap then return end
    for _, player in ipairs(Players:GetPlayers()) do
        local hrp = getHumanoidRootPart(player)
        if hrp then
            for block in pairs(trackedBlocks) do
                if block.Parent and not block.Anchored and heldBlocksByPlayer[player] ~= block
                    and not (debugRecentThrow[block] and now - debugRecentThrow[block] < 0.6) then
                    local off = block.Position - hrp.Position
                    local horiz = Vector3.new(off.X, 0, off.Z).Magnitude
                    if horiz < 1.0 + block.Size.Magnitude / 2 + 0.6 and math.abs(off.Y) < 3.5 then
                        local v = block.AssemblyLinearVelocity
                        local h = Vector3.new(v.X, 0, v.Z)
                        local vy = math.min(v.Y, debugPushCap)
                        if h.Magnitude > debugPushCap or vy < v.Y then
                            if h.Magnitude > debugPushCap then h = h.Unit * debugPushCap end
                            block.AssemblyLinearVelocity = Vector3.new(h.X, vy, h.Z)
                        end
                    end
                end
            end
        end
    end
end)

-- 入力ひとつを行う。外から来た入力のほか、まとめて送る行動（Actions）の各手もここを通る

handleInput = function(player, inputType, inputData)
        local humanoid = getHumanoid(player)
        if not humanoid then return end
        -- 確かめ用の行動（時間を進める・物を並べ直す）は、試しで起動した庭でだけ通す。ほかは知らない行動と同じ扱い
        if type(inputType) == "string" and string.sub(inputType, 1, 5) == "Debug" and not snowHooks.debugEnabled then
            setResult(player, "InvalidAction")
            return
        end
        if snowHooks.animalInput and snowHooks.animalInput(player, inputType, inputData) then
            return
        end
        if snowHooks.onInput then
            snowHooks.onInput(player, inputType)
        end
        if inputType ~= "View" and inputType ~= "Jump" then
            cancelPending(player)
        end
        if inputType ~= "View" and textHooks.noteInput then
            textHooks.noteInput(player, inputType, inputData)
        end
        -- 目線の上下（Look で見た先の高さ）は、Look・View・Wait・Face のほかの行動をしたら水平に戻す。
        -- 速さで戻すと、MoveTo の歩き終わりの惰性で、並びの次の Look の目線まで戻ってしまうため
        if inputType ~= "Look" and inputType ~= "View" and inputType ~= "Wait" and inputType ~= "Face" then
            local hrpP = getHumanoidRootPart(player)
            if hrpP and hrpP:GetAttribute("LookPitch") ~= 0 then
                hrpP:SetAttribute("LookPitch", 0)
            end
        end
        -- 写真のために寄せた絵は、Photo のほかの行動をしたら戻す（Look・View・Wait でも戻す。寄せたままの景色の絵が続かないように）
        if inputType ~= "Photo" then
            snowHooks.photoClear(player)
        end

        if inputType == "MoveTo" and type(inputData) == "table" and inputData.name ~= nil then
            local part = findNamed(inputData.name)
            if not part then
                setResult(player, "MoveToFailed:NoSuchName:" .. tostring(inputData.name))
                return
            end
            local hrp = getHumanoidRootPart(player)
            local goal = approachGoal(player, partsOfNamed(part), 0.5)
            if hrp and math.sqrt((goal.X - hrp.Position.X) ^ 2 + (goal.Z - hrp.Position.Z) ^ 2) < PATH_GOAL_ARRIVE then
                snowHooks.gazeAt(player, part)
                setResult(player, "MoveToReached")
                return
            end
            local ok, res = walkAlongPath(player, humanoid, goal)
            if ok then
                -- 着いたら、その物のほうを見る（道を引き直しても引き継ぐ。snowHooks.gazeAt）
                if activePaths[player] then activePaths[player].face = part end
                setResult(player, res.adjusted and "MoveToStarted:Nearby" or "MoveToStarted")
            else
                setResult(player, "MoveFailed:" .. res)
            end
        elseif inputType == "MoveTo" and inputData and inputData.position then
            local targetPosition = parsePosition(inputData.position)
            if not targetPosition then
                setResult(player, "MoveToFailed:InvalidPosition")
                return
            end
            if lastJumpAt[player] and os.clock() - lastJumpAt[player] < PATH_JUMP_DIRECT then
                -- 跳んだ直後は、跳ぶ先へまっすぐ（木箱や屋根に乗る）
                cancelPath(player)
                humanoid:MoveTo(targetPosition)
                jumpMoves[player] = { target = targetPosition, at = os.clock() }
                setResult(player, "MoveToStarted:Jump")
                return
            end
            local ok, res = walkAlongPath(player, humanoid, targetPosition)
            if ok then
                setResult(player, res.adjusted and "MoveToStarted:Nearby" or "MoveToStarted")
            else
                setResult(player, "MoveFailed:" .. res)
            end
        elseif inputType == "GoIn" then
            -- 庭から家へ戻る（本体の leave_garden のときにサテライトの leave が送る。2026-11-11 カノン
            -- 「柚月が庭に居ない時でも柚月のモデルが残ったまま」）。体を家の前へ戻し、体と持っている物に
            -- AtHome を付ける。描画の側は AtHome の付いた物を描かない（庭を見る画面からも消える）。
            -- 持っている物は手に持ったまま一緒に隠す（次に庭へ出たとき、持ったまま出てくる）
            cancelPath(player)
            humanoid:CancelMoveTo()
            local hrp = getHumanoidRootPart(player)
            if hrp then
                hrp.CFrame = CFrame.lookAt(PLAYER_SPAWN_POSITION, PLAYER_SPAWN_POSITION + Vector3.new(0.002, 0, -1))
                hrp.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
                hrp.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
                hrp:SetAttribute("AtHome", true)
            end
            local held = heldBlocksByPlayer[player]
            if held and held.Parent then
                held:SetAttribute("AtHome", true)
            end
            snowHooks.faceReset(player) -- 家に戻ったら、いつもの顔へ
            setResult(player, "WentIn")
        elseif inputType == "StepOut" then
            -- 家から庭へ出る（サテライトの enter が送る）: ポーチの前に、家に背を向けて立つ
            snowHooks.faceRefresh(player)
            snowHooks.faceReset(player) -- 家に戻った知らせが届いていなかったときも、出たときはいつもの顔
            cancelPath(player)
            humanoid:CancelMoveTo()
            local hrp = getHumanoidRootPart(player)
            -- 家にいる間に隠していた体と持っている物を、また描くようにする（GoIn の逆）
            if hrp then
                hrp:SetAttribute("AtHome", false)
            end
            local heldNow = heldBlocksByPlayer[player]
            if heldNow and heldNow.Parent then
                heldNow:SetAttribute("AtHome", false)
            end
            if not hrp then
                setResult(player, "SteppedOut")
                return
            end
            hrp.CFrame = CFrame.new(PLAYER_SPAWN_POSITION)
            hrp.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
            hrp.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
            -- ちょうど南（回転なし）を指すと、エンジンが描画の側へ向きを送らず、目の絵が前の向きのまま撮れる（2026-11-07）。
            -- 一拍おいて、ごくわずかに傾けた南へ向き直す。結果は向き直してから出す（並びの次の手が古い向きで始まらないように）
            task.delay(0.15, function()
                local h = getHumanoidRootPart(player)
                if h then
                    local p = h.Position
                    h.CFrame = CFrame.lookAt(p, p + Vector3.new(0.002, 0, -1))
                end
                setResult(player, "SteppedOut")
            end)
        elseif inputType == "Stop" then
            cancelPath(player)
            humanoid:CancelMoveTo()
            setResult(player, "Stopped")
        elseif inputType == "Jump" then
            lastJumpAt[player] = os.clock()
            humanoid.JumpPower = CLIMB_JUMP_POWER -- 屋根へ登る途中の強さを、ふだんのジャンプへ持ち越さない
            humanoid.Jump = true
            setResult(player, "Jumped")
        elseif inputType == "Climb" then
            climbOnto(player, inputData)
        elseif inputType == "Wait" then
            startWait(player, inputData)
        elseif inputType == "Kick" then
            kickObject(player, inputData)
        elseif inputType == "Relocate" then
            snowHooks.relocate(player, inputData)
        elseif inputType == "TakeOut" then
            snowHooks.takeOut(player, inputData)
        elseif inputType == "PutAway" then
            snowHooks.putAway(player, inputData)
        elseif inputType == "MakeSnowball" then
            snowHooks.makeSnowball(player)
        elseif inputType == "Roll" then
            snowHooks.roll(player, inputData)
        elseif inputType == "DebugSnowClock" then -- 確かめ用: 雪が溶ける時間を進める
            snowHooks.debugClock(player, inputData)
        elseif inputType == "Scoop" then
            snowHooks.scoop(player, inputData)
        elseif inputType == "Unmold" then
            snowHooks.unmold(player, inputData)
        elseif inputType == "Light" then
            snowHooks.light(player, inputData)
        elseif inputType == "DebugWinter" then -- 確かめ用: つらら・バケツの氷・足あとの時間を進める
            snowHooks.debugWinter(player, inputData)
        elseif inputType == "DebugFlowers" then -- 確かめ用: 花の季節の段階を決め打ちにする（「花の季節」の節）
            snowHooks.debugFlowers(player, inputData)
        elseif inputType == "DebugAnimal" then -- 確かめ用: 庭に来る動物を呼ぶ・帰す（「庭に来る動物」の節）
            snowHooks.debugAnimal(player, inputData)
        elseif inputType == "Sit" then -- ベンチに腰かける（「ベンチに腰かける」の節）
            snowHooks.sit(player, inputData)
        elseif inputType == "Stand" then
            snowHooks.stand(player)
        elseif inputType == "Pickup" then
            -- 軒のつらら（Icicles_East / Icicles_West）は、一本折って持つ（「冬の庭」の節）
            -- 木の下の落ち葉（FallenLeaves_…）は、ひとかかえ持つ（「落ち葉の山」の節）
            if not (snowHooks.pickIcicle and snowHooks.pickIcicle(player, inputData))
                and not (fruitHooks.pickLeaves and fruitHooks.pickLeaves(player, inputData)) then
                pickupBlock(player, inputData)
            end
        elseif inputType == "Place" then
            placeBlock(player, inputData)
        elseif inputType == "Throw" then
            throwBlock(player, inputData)
        elseif inputType == "Look" then
            cancelPath(player)
            lookToward(player, inputData)
        elseif inputType == "View" then
            setCameraView(player, inputData)
        elseif inputType == "Face" then -- 表情を選ぶ（「表情」の節）
            snowHooks.face(player, inputData)
        elseif inputType == "Photo" then
            snowHooks.photo(player, inputData)
        elseif inputType == "PhotoEnd" then
            -- サテライトが、写真を撮り終えたあとに送る。寄せた絵と目線は、上で戻してある。結果の文は書き換えない
            local _ = nil
        elseif inputType == "DebugMandala" then -- [一時的] 積み木を散らす件の試し
            layoutMandala(type(inputData) == "table" and inputData or {})
            setResult(player, "MandalaReset")
        elseif inputType == "DebugPushCap" then -- [一時的] 積み木を散らす件の試し
            local cap = type(inputData) == "table" and tonumber(inputData.cap) or nil
            debugPushCap = (cap and cap > 0) and cap or nil
            setResult(player, "PushCap:" .. tostring(debugPushCap))
        elseif inputType == "DebugProblem" then -- 確かめ用: 「伝えておきますね」の文が logs/garden_problems.txt に届くか
            setResult(player, "DebugProblem", "（確かめ用）道具の側の不具合として記録します。柚月のせいではありません。ご主人様に伝えておきますね。")
        elseif inputType == "DebugFall" then -- 確かめ用: 物（name）を庭の外の下へ落とす。name が無ければ体を落とす
            local part = type(inputData) == "table" and findNamed(inputData.name) or nil
            if part then
                part.Anchored = false
                part.CFrame = CFrame.new(60, -250, 60)
            else
                local hrp = getHumanoidRootPart(player)
                if hrp then hrp.CFrame = CFrame.new(60, -250, 60) end
            end
            setResult(player, "DebugFall")
        elseif inputType == "DebugFruit" then -- 確かめ用: 実が芽を出す・枝に実が戻るのを早める
            snowHooks.debugFruit(player, inputData)
        elseif inputType == "DebugMoon" then -- 確かめ用: Look・Photo が見る月の高さと方位を決め打ちにする（{} で本物に戻す）
            local d = type(inputData) == "table" and inputData or {}
            if tonumber(d.alt) and tonumber(d.az) then
                snowHooks.moonForce = { alt = tonumber(d.alt), az = tonumber(d.az), phase = tonumber(d.phase) }
            else
                snowHooks.moonForce = nil
            end
            local alt, az, up, seen, new = snowHooks.moonNow()
            setResult(player, "MoonDebug:alt=" .. string.format("%.1f", alt) .. ":az=" .. string.format("%.1f", az)
                .. ":up=" .. tostring(up) .. ":seen=" .. tostring(seen) .. ":new=" .. tostring(new))
        elseif inputType == "DebugCrates" then -- [一時的] 木箱の試し
            layoutCrates(type(inputData) == "table" and inputData or {})
            setResult(player, "CratesReset")
        else
            setResult(player, "InvalidAction")
        end
end

if AgentInputService then
    AgentInputService.InputReceived:Connect(function(player, inputType, inputData)
        -- 並びの途中で別の行動が来たら、並びを止めて残りを返してから、その行動を行う（見え方の切り替えは止めない）
        if inputType ~= "View" and actionRuns[player] then
            stopRun(player, "Interrupted")
        end
        if inputType == "Actions" then
            startRun(player, inputData)
            return
        end
        handleInput(player, inputType, inputData)
    end)
end


--------------------------------------------------------------------------------
-- MAIN LOOP
--------------------------------------------------------------------------------

RunService.Heartbeat:Connect(function(dt)
    for _, player in ipairs(Players:GetPlayers()) do
        local hrp = getHumanoidRootPart(player)
        if hrp and hrp.Position.Y < OUT_OF_BOUNDS_Y then
            resetPlayerToSpawn(player)
            setResult(player, "BodyReturned")
        end
    end

    -- Update held blocks
    for player, heldBlock in pairs(heldBlocksByPlayer) do
        local hrp = getHumanoidRootPart(player)
        if hrp and heldBlock then
            -- 腰かけている間は、体が下がった分（snowHooks.sitDrop）だけ持っている物も下げる
            local drop = (snowHooks.sitDrop and (hrp:GetAttribute("Sitting") or "") ~= "") and snowHooks.sitDrop or 0
            heldBlock.Position = hrp.Position + HOLD_OFFSET - Vector3.new(0, drop, 0)
            heldBlock.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
            heldBlock.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
        end
    end

    -- Animate placing blocks
    local i = 1
    while i <= #placingBlocks do
        local p = placingBlocks[i]
        p.elapsed = p.elapsed + dt
        local alpha = math.min(p.elapsed / p.duration, 1)
        -- Smooth ease-out
        local t = 1 - (1 - alpha) * (1 - alpha)
        p.block.CFrame = p.startCFrame:Lerp(p.targetCFrame, t)

        if alpha >= 1 then
            p.block.Anchored = false
            p.block.CanCollide = true
            setPickupMetadata(
                p.block,
                p.block:GetAttribute("ItemColorName"),
                p.block:GetAttribute("RenderRole")
            )
            local impactState = rockImpactStates[p.block]
            if impactState then
                impactState.ignoreUntil = os.clock() + 0.15
            end
            table.remove(placingBlocks, i)
            if snowHooks.afterPlace then
                snowHooks.afterPlace(p.player, p.block)
            end
            if snowHooks.nest then
                snowHooks.nest.afterPlace(p.block) -- 木に掛けた巣箱は、幹に留める
            end
            if fruitHooks.leavesAfterPlace then
                fruitHooks.leavesAfterPlace(p.block) -- 落ち葉の山に重ねた落ち葉は、ひとつの山になる
            end
        else
            i = i + 1
        end
    end

    local thrownIndex = 1
    while thrownIndex <= #thrownBlocks do
        local thrown = thrownBlocks[thrownIndex]
        if not thrown.block.Parent then
            table.remove(thrownBlocks, thrownIndex)
        else
            thrown.elapsed = thrown.elapsed + dt
            if thrown.elapsed >= thrown.duration then
                thrown.block.CanCollide = true
                table.remove(thrownBlocks, thrownIndex)
            else
                thrownIndex = thrownIndex + 1
            end
        end
    end

    for block, _ in pairs(trackedBlocks) do
        if not block.Parent then
            trackedBlocks[block] = nil
            rockImpactStates[block] = nil
        elseif block.Position.Y < OUT_OF_BOUNDS_Y then
            -- 柚月の物は消さない。柵の中の、落ちた所に近い空いた所へ戻す（「庭の外へ落ちた物を戻す」の節）
            if snowHooks.returnFallen then
                snowHooks.returnFallen(block)
            end
        end
    end
end)

--------------------------------------------------------------------------------
-- INITIALIZATION
--------------------------------------------------------------------------------

-- 庭に入ってよい名前（start_garden.py が今の起動の "allow_names" に書く。本番は柚月の名前だけ）。
-- 席は一つなので、見るだけの画面のチャット（「Player-xxxx」で入る）などに柚月の席を取られないよう、ほかの名前の体はすぐ外す。
-- 名前の決まりが書かれていない庭（試験用の庭）は、誰でも入れる
snowHooks.allowJoin = function(player)
    local ok, v = pcall(function() return gardenStore:GetAsync("allow_names") end)
    if not ok or type(v) ~= "table" or type(v.names) ~= "table" or #v.names == 0 then
        return true
    end
    for _, n in ipairs(v.names) do
        if player.Name == n then return true end
    end
    print("[garden] 入ってよい名前ではないので外しました: " .. tostring(player.Name))
    pcall(function() player:Kick("この庭は見るだけの画面からは入れません。") end)
    return false
end

Players.PlayerAdded:Connect(function(player)
    if not snowHooks.allowJoin(player) then
        return
    end
    setupPlayer(player, true)
    if snowHooks.refreshSky then
        snowHooks.refreshSky()
    end
end)
Players.PlayerRemoving:Connect(cleanupPlayer)

for _, player in ipairs(Players:GetPlayers()) do
    setupPlayer(player, false)
end

--------------------------------------------------------------------------------
-- 表情（Face。2026-12-25）
--------------------------------------------------------------------------------
-- 柚月が自分で選ぶ。庭の側から勝手に変えることはしない。選んだ顔は、ほかの顔を選ぶか、家に戻る（GoIn）まで続く。
-- 体の属性 Face（描画が使う名前。空ならいつもの顔）と FaceText（「あなた」の行に出す文）に出す。
-- 体の形（player.glb）に表情が入っているかは、start_garden.py が調べて、今の起動の "faces" に名前を書く。
-- 入っていない体（公開版の人形など）では、説明（FaceNames）にも出さない。
;(function()
local FACES = {
    { key = "", ja = "ふつう", words = { "normal", "neutral", "default", "いつもの", "いつも", "普通", "もと", "元" } },
    { key = "Happy", ja = "うれしい", words = { "happy", "smile", "joy", "嬉しい", "笑顔", "えがお", "うれしそう", "嬉しそう", "うれしい気持ち", "にっこり", "にこにこ" } },
    { key = "Laugh", ja = "わらう", words = { "laugh", "laughing", "笑う", "笑い", "大笑い", "笑った", "笑ってる", "笑っている", "わらった", "わらってる", "わらっている" } },
    { key = "Wink", ja = "ウインク", words = { "wink", "ウィンク", "ウインクした", "ウインクする", "片目を閉じる", "片目をつぶる" } },
    { key = "Shy", ja = "照れる", words = { "shy", "blush", "embarrassed", "てれる", "てれ", "てれた", "てれてる", "照れてる", "照れている", "照れくさい", "恥ずかしそう", "照れ", "照れた", "恥ずかしい", "はずかしい" } },
    { key = "Pout", ja = "むっ", words = { "pout", "angry", "mad", "むっとした", "むっとする", "むー", "怒った", "怒る", "すねる", "すねた", "拗ねる", "拗ねた", "すねてる", "拗ねてる", "むっとしてる", "怒ってる", "不満", "不機嫌" } },
    { key = "Sad", ja = "しょんぼり", words = { "sad", "cry", "tears", "悲しい", "かなしい", "泣く", "泣きそう", "さみしい", "寂しい", "さびしい", "悲しそう", "泣いた", "泣いてる", "しょんぼりした", "しょんぼりしてる", "しょぼん" } },
    { key = "Yawn", ja = "あくび", words = { "yawn", "sleepy", "眠い", "ねむい", "眠そう", "ねむそう", "眠たい", "ねむたい", "あくびした", "あくびする" } },
    { key = "Surprised", ja = "びっくり", words = { "surprised", "surprise", "shock", "驚く", "驚き", "おどろく", "驚いた", "驚いてる", "驚いている", "おどろいた", "びっくりした", "びっくりしてる" } },
    { key = "Closed", ja = "目を閉じる", words = { "closed", "eyesclosed", "closeeyes", "目を閉じた", "目をつぶる", "目をとじる", "目をつむる", "目をつぶった", "目をつむった", "目を閉じている", "目を閉じてる" } },
}
local byWord, byKey = {}, {}
for _, f in ipairs(FACES) do
    byKey[f.key] = f
    byWord[f.ja] = f
    if f.key ~= "" then byWord[string.lower(f.key)] = f end
    for _, w in ipairs(f.words) do byWord[w] = f end
end

-- key -> true（体に入っている表情）。nil はまだ分からない（start_garden.py がまだ書いていない）、空の表は表情の無い体
local ready = nil
local function faces()
    if ready and next(ready) then return ready end
    return nil
end
-- 保存庫を読むと待ちが入る。行動（Face）の途中で待つと、並びの結果に前の文が拾われるので、別の流れで、書かれるまで読む
task.spawn(function()
    local tries = 0
    while true do
        local ok, v = pcall(function() return gardenStore:GetAsync("faces") end)
        if ok and type(v) == "table" and type(v.names) == "table" then
            local got = {}
            for _, n in pairs(v.names) do
                if type(n) == "string" and n ~= "" and byKey[n] then got[n] = true end
            end
            ready = got
            break
        end
        -- 書かれるまで読み続ける（読めないだけのときに「表情の無い体」と言わないため）
        tries = tries + 1
        task.wait(tries < 120 and 1 or 15)
    end
    for _, player in ipairs(Players:GetPlayers()) do snowHooks.faceRefresh(player) end
end)

-- 選べる顔の名前を、並びの順でつないだもの（「ふつう」は最後）
local function nameList()
    local have, list = faces(), {}
    if not have then return "" end
    for _, f in ipairs(FACES) do
        if f.key ~= "" and have[f.key] then table.insert(list, f.ja) end
    end
    table.insert(list, "ふつう")
    return table.concat(list, "・")
end

local function wear(player, key)
    local hrp = getHumanoidRootPart(player)
    if hrp then hrp:SetAttribute("Face", key) end
    player:SetAttribute("Face", key)
    player:SetAttribute("FaceText", key == "" and "" or ("「" .. byKey[key].ja .. "」の顔をしています"))
end

-- 説明に出す名前と、描画への印（体の属性 Face は、表情の入った体にだけ付ける。無い間、描画は体の変形に触らない）
snowHooks.faceRefresh = function(player)
    player:SetAttribute("FaceNames", nameList())
    local hrp = getHumanoidRootPart(player)
    if hrp and faces() and hrp:GetAttribute("Face") == nil then hrp:SetAttribute("Face", player:GetAttribute("Face") or "") end
end
snowHooks.faceReset = function(player)
    if (player:GetAttribute("Face") or "") ~= "" then wear(player, "") end
end

snowHooks.face = function(player, inputData)
    if not faces() then
        setResult(player, ready and "FaceFailed:NoFaces" or "FaceFailed:NotYet")
        return
    end
    local d = type(inputData) == "table" and inputData or {}
    local want = nil
    for _, k in ipairs({ "face", "look", "name", "to", "mode", "expression", "type" }) do
        if type(d[k]) == "string" and d[k] ~= "" then
            want = d[k]
            break
        end
    end
    if not want then
        setResult(player, "FaceFailed:Missing")
        return
    end
    local w = string.lower((string.gsub(want, "[%s%p]", "")))
    for _, c in ipairs({ "！", "？", "。", "、", "「", "」", "『", "』", "（", "）", "　", "～", "〜", "♪", "♡", "☆", "★", "…", "・" }) do w = string.gsub(w, c, "") end
    local f = byWord[w]
    if not f then
        -- 「うれしい顔」「笑顔の表情」のように書かれた分
        for _, tail in ipairs({ "な顔", "の顔", "顔", "の表情", "な表情", "表情" }) do
            if not f and #w > #tail and string.sub(w, -#tail) == tail then f = byWord[string.sub(w, 1, #w - #tail)] end
        end
    end
    if not f or (f.key ~= "" and not faces()[f.key]) then
        -- 頼まれた名前は、符号には入れない（「Started」「Walking」が入ると、まだ続いている行動と取り違える）
        setResult(player, "FaceFailed:NoSuch", snowHooks.faceText(player, "FaceFailed", "NoSuch", #want <= 60 and (string.gsub(want, "%c", " ")) or nil))
        return
    end
    wear(player, f.key)
    setResult(player, "Face:" .. (f.key == "" and "Normal" or f.key))
end

snowHooks.faceText = function(player, head, a1, a2)
    if head == "Face" then
        local f = byKey[a1]
        if not f then return "いつもの顔に戻りました。" end
        return "「" .. f.ja .. "」の顔になりました。自分の顔は、garden_view の mode を front にすると見られます。"
    end
    local first = "ふつう"
    for _, f in ipairs(FACES) do
        if f.key ~= "" and faces() and faces()[f.key] then
            first = f.ja
            break
        end
    end
    local how = "いま選べる顔は、" .. nameList() .. "です。face に入れて送ってみてください（例: {\"do\": \"Face\", \"face\": \"" .. first .. "\"}）。"
    if a1 == "NoFaces" then return "この庭の体には、まだ表情が付いていません。あなたのせいではありません。ほかの行動は、今まで通りにできます。" end
    if a1 == "NotYet" then return "体の表情を、庭の側でまだ用意できていません。あなたのせいではありません。ほかの行動は、今まで通りにできます。用意ができると、garden_help に選べる顔の名前が出ます。" end
    if a1 == "Missing" then return "どの顔にするかが、道具に届きませんでした。" .. how end
    return ((a2 and a2 ~= "") and ("「" .. a2 .. "」という顔") or "その顔") .. "は、まだこの庭にありませんでした。" .. how
end

Players.PlayerAdded:Connect(function(player) pcall(snowHooks.faceRefresh, player) end)
end)()

--------------------------------------------------------------------------------
-- 模様替え（Relocate。2026-11-07 カノン「レイアウト変更出来たほうが面白い」）
--------------------------------------------------------------------------------
-- ベンチ・看板・花壇・飛び石・茂み・木（柵の外の木も）・池・芽を、別の場所へ動かす（向きも変えられる）。家と柵と地面は動かせない。
-- 持ち上げて運ぶのではなく模様替えの行動: 体がその物のそばへ歩き、置き先のそばへ歩いてから、物を移す。
-- 置き先にほかの物や体があれば置かず、空いている近くの場所を文で案内する。柚子の木は実ごと動く。
-- 並びは保存庫の "objects" の extra.layout に残る（庭を起動し直しても、柚月が決めた並びのまま）。元に戻す仕組みは作らない。
;(function()
local RELOCATABLE = { Bench = true, Sign = true, FlowerBed = true, PathStone = true, Bush = true, Tree = true, Pond = true, YuzuSprout = true, Shed = true,
    FeedTable = true, Sunflower = true, Field = true, GardenLamp = true }
local RELOCATE_LIMIT = 42 -- 置き先の x・z（見えない壁 ±44 の内側）
local RELOCATE_REACH = 3 -- 物の縁からこの距離まで近づけば、手が届く

local function relocatable(part)
    return part and part:IsA("Part") and RELOCATABLE[part:GetAttribute("RenderRole")] == true
end

-- その物と一緒に動く物（木に付いている実）
local function riders(part)
    local list = {}
    local prefix = part.Name .. ":"
    for key, f in pairs(fruitHooks.fruitsOnTree or {}) do
        if f and f.Parent and string.sub(key, 1, #prefix) == prefix then
            table.insert(list, f)
        end
    end
    -- 木に掛けてある巣箱（「巣箱」の節）
    if snowHooks.nest then
        for _, b in ipairs(snowHooks.nest.on(part.Name)) do table.insert(list, b) end
    end
    -- 畑の株と、畑の上に載っている物（「畑と種まき」の節）
    if fruitHooks.fieldRiders then
        for _, b in ipairs(fruitHooks.fieldRiders(part)) do table.insert(list, b) end
    end
    return list
end

-- 木に付いている実を、木の今の場所の実の付く所へ移す
local function moveRiders(part)
    local slots = fruitHooks.treeSlots and fruitHooks.treeSlots()[part.Name]
    if not slots then return end
    local prefix = part.Name .. ":"
    for key, f in pairs(fruitHooks.fruitsOnTree or {}) do
        if f and f.Parent and string.sub(key, 1, #prefix) == prefix then
            local i = tonumber(string.sub(key, #prefix + 1))
            if i and slots[i] then
                f.CFrame = CFrame.new(slots[i])
            end
        end
    end
end

-- 置き先の CFrame（高さは今のまま。向きは今の向きに turn を足す。turn の正は Look と同じ右回り）
local function targetCFrame(part, x, z, turn)
    local yaw = yawOf(part) - math.rad(tonumber(turn) or 0)
    return CFrame.new(x, part.Position.Y, z) * CFrame.Angles(0, yaw, 0)
end

-- 置き先で当たる物の名前（無ければ空）。木は茂みの広さ、池・飛び石は上の物まで見る
-- 置き先で場所をとる広さ（中心と箱）。木は茂みの広さ、池・飛び石は上の物まで見る
local function footprint(part, cf)
    local role = part:GetAttribute("RenderRole")
    local s = part.Size
    local box = Vector3.new(s.X + 0.4, math.max(s.Y, 1) + 0.2, s.Z + 0.4)
    local center = cf.Position
    if role == "Tree" or (role == "YuzuSprout" and part:GetAttribute("SproutStage") == "tree") then
        box = Vector3.new(4.5, 7, 4.5)
        center = Vector3.new(center.X, 3.6, center.Z)
    elseif role == "Pond" or role == "PathStone" then
        box = Vector3.new(s.X + 0.4, 1.2, s.Z + 0.4)
        center = Vector3.new(center.X, 0.6, center.Z)
    end
    return center, box
end

local function blockersAt(part, cf)
    local center, box = footprint(part, cf)
    local exclude = { part, findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow") }
    for _, f in ipairs(riders(part)) do table.insert(exclude, f) end
    for _, held in pairs(heldBlocksByPlayer) do table.insert(exclude, held) end -- 手に持っている物は体と一緒にある
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = exclude
    local l = cf.LookVector
    local rot = CFrame.Angles(0, atan2Yaw(-l.X, -l.Z), 0)
    local role = part:GetAttribute("RenderRole")
    if role == "Tree" or role == "YuzuSprout" then
        rot = CFrame.new() -- 木と芽の茂みは丸いので、向きを変えても場所をとる広さは同じ
    end
    local names, seen = {}, {}
    local hits = Workspace:GetPartBoundsInBox(CFrame.new(center) * rot, box, params)
    -- 庭園灯は、腕の先のランタンも（「庭園灯」の節。物置の壁などに埋まらないように）
    if role == "GardenLamp" and snowHooks.lampArm then
        for _, hit in ipairs(Workspace:GetPartBoundsInBox(snowHooks.lampArm(cf))) do
            local skip = false
            for _, x in ipairs(exclude) do
                if x == hit then skip = true end
            end
            if not skip then table.insert(hits, hit) end
        end
    end
    for _, hit in ipairs(hits) do
        if hit:IsA("BasePart") then
            local n = isCharacterPart(hit) and "Body" or hit.Name
            if not seen[n] then
                seen[n] = true
                table.insert(names, n)
            end
        end
    end
    return names
end

-- 置き先の近くで空いている所（無ければ nil）
local function freeNear(part, x, z, turn)
    for r = 1, 8 do
        for k = 0, 7 do
            local a = k * math.pi / 4
            local cx, cz = x + math.cos(a) * r, z + math.sin(a) * r
            if math.abs(cx) <= RELOCATE_LIMIT and math.abs(cz) <= RELOCATE_LIMIT
                and #blockersAt(part, targetCFrame(part, cx, cz, turn)) == 0 then
                return cx, cz
            end
        end
    end
    return nil
end

local function blockedResult(player, part, x, z, turn, names)
    local hx, hz = freeNear(part, x, z, turn)
    local list = table.concat(names, ",", 1, math.min(#names, 3))
    if hx then
        setResult(player, "RelocateFailed:Blocked:" .. part.Name .. ":" .. list .. ":" .. round(hx, 1) .. ":" .. round(hz, 1))
    else
        setResult(player, "RelocateFailed:Blocked:" .. part.Name .. ":" .. list)
    end
end

-- 固定した物を CFrame で動かしたあと、エンジンに残る「台の速さ」を消す（2026-11-29）。
-- clawblox は、固定した物（Anchored）の位置が書かれるたびに、その1コマの移動量÷時間を「この台の速さ」として覚え、
-- 次に書かれるまで消さない（本体の physics/assemblies.rs の kinematic_linear_velocities）。上に立った体はこの速さ
-- （上限 24）で運ばれる。模様替えや起動時の並べ直しで動いたベンチに腰かけると、体が動かした向きへ流され、
-- 座る節が 0.2 秒おきに座面へ戻すので、腰かけたまま左右に跳んで見えた（カノン「反復横跳び」）。
-- 物理が一度進んだあとに同じ CFrame をもう一度書くと、移動量 0 で上書きされて速さが 0 に戻る。
do
    local stillQueue = {} -- part -> 書き直す時刻
    snowHooks.settleStill = function(part)
        if part then stillQueue[part] = os.clock() + 0.1 end
    end
    RunService.Heartbeat:Connect(function()
        if next(stillQueue) == nil then return end
        local now = os.clock()
        for part, at in pairs(stillQueue) do
            if now >= at then
                stillQueue[part] = nil
                if part.Parent and part.Anchored then
                    part.CFrame = part.CFrame
                end
            end
        end
    end)
end

-- 物を置き先へ移す（体や実もそろえる）
local function place(part, cf)
    -- 餌台は、上に置いてある種ごと動かす（種を載せている柚子も一緒に。2026-12-19）
    local carry = part:GetAttribute("RenderRole") == "FeedTable" and snowHooks.feeder and snowHooks.feeder.carry() or {}
    -- 畑は、株と、上に載っている物ごと動かす（「畑と種まき」の節。動かす前の並びを覚えて、動かしたあとに付いてこさせる）
    local fieldCarry = fruitHooks.fieldCarry and fruitHooks.fieldCarry(part) or nil
    local from = part.Position
    part.Anchored = true
    part.CFrame = cf
    if fieldCarry then fieldCarry() end
    for _, seed in ipairs(carry) do
        seed.CFrame = CFrame.new(cf.Position + (seed.Position - from))
        seed.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        seed.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    end
    if part:GetAttribute("RenderRole") == "YuzuSprout" and fruitHooks.applySproutStage then
        fruitHooks.applySproutStage(part)
    end
    moveRiders(part)
    if snowHooks.nest then snowHooks.nest.follow(part) end
    if fruitHooks.leavesFollow then fruitHooks.leavesFollow(part) end
    -- 動かした物と、一緒に動いた物に残る「台の速さ」を消す（上の settleStill）
    snowHooks.settleStill(part)
    for _, r in ipairs(riders(part)) do snowHooks.settleStill(r) end
    for _, seed in ipairs(carry) do snowHooks.settleStill(seed) end
end

-- stage: nil（そばへ歩く前）/ "near"（物のそば）/ "placing"（置き先のそば）
local function relocate(player, inputData, stage)
    if type(inputData) ~= "table" or inputData.name == nil then
        setResult(player, "RelocateFailed:MissingTarget")
        return
    end
    local part = findNamed(inputData.name)
    if not part then
        setResult(player, "RelocateFailed:NoSuchName:" .. tostring(inputData.name))
        return
    end
    if not relocatable(part) then
        if part:GetAttribute("IsPickupObject") or snowObjects[part] then
            setResult(player, "RelocateFailed:UsePickup:" .. part.Name)
        elseif part:GetAttribute("RenderRole") == "FieldPlant" then
            setResult(player, "RelocateFailed:WithField:" .. part.Name) -- 畑の株は、畑ごと動かす（「畑と種まき」の節）
        else
            setResult(player, "RelocateFailed:Fixed:" .. part.Name)
        end
        return
    end
    local to = parsePosition(inputData.to or inputData.position)
    if not to then
        setResult(player, "RelocateFailed:MissingTo:" .. part.Name)
        return
    end
    local turn = tonumber(inputData.turn) or 0
    if math.abs(to.X) > RELOCATE_LIMIT or math.abs(to.Z) > RELOCATE_LIMIT then
        setResult(player, "RelocateFailed:OutsideGarden:" .. part.Name)
        return
    end
    local cf = targetCFrame(part, to.X, to.Z, turn)
    local names = blockersAt(part, cf)
    -- 体は置き先のそばへ歩いてから置くので、体だけが当たっているうちは先へ進む（置く直前にもう一度見る）
    local others = {}
    for _, n in ipairs(names) do
        if n ~= "Body" or stage == "placing" then table.insert(others, n) end
    end
    if #others > 0 then
        blockedResult(player, part, to.X, to.Z, turn, others)
        return
    end

    if stage == nil then
        local hx, _, hz = halfExtents(part)
        if not canReach(player, part.Position, math.max(hx, hz) + RELOCATE_REACH) then
            walkThen(player, "Relocate", approachGoal(player, { part }, 0.5), function()
                relocate(player, inputData, "near")
            end)
            return
        end
        stage = "near"
    end
    if stage == "near" then
        -- 置き先の縁のそばへ歩く（置き先の上には立たない）
        -- 向きを変えたあとの広さ（横の回転で x・z が入れ替わる分も含めて、大きい方で囲む）
        local _, box = footprint(part, cf)
        local hx = math.max(box.X, box.Z) / 2
        local hz = hx
        local b = { minX = to.X - hx, maxX = to.X + hx, minY = 0, maxY = 1, minZ = to.Z - hz, maxZ = to.Z + hz }
        local hrp = getHumanoidRootPart(player)
        -- 体の当たり（横 2×2）が置き先の広さに掛かっていれば、外へ出てから置く
        local inside = hrp and hrp.Position.X > b.minX - 1.6 and hrp.Position.X < b.maxX + 1.6
            and hrp.Position.Z > b.minZ - 1.6 and hrp.Position.Z < b.maxZ + 1.6
        if inside or not canReach(player, Vector3.new(to.X, hrp and hrp.Position.Y or 0, to.Z), math.max(hx, hz) + RELOCATE_REACH) then
            -- 置き先の四方・四隅（広さの外へ体ひとつ分＋余裕）のうち、ほかの物でふさがっていない所で、体に一番近い所へ歩く
            -- （動かす物の今の場所や木・柵のある側を選ぶと、そこに立てずに置き先の中で止まることがあるため）
            local d = hx + 2.2
            local best, bestDist = nil, math.huge
            local op = OverlapParams.new()
            op.FilterType = Enum.RaycastFilterType.Exclude
            op.FilterDescendantsInstances = { findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow"), player.Character }
            for _, o in ipairs({ { 1, 0 }, { -1, 0 }, { 0, 1 }, { 0, -1 }, { 1, 1 }, { 1, -1 }, { -1, 1 }, { -1, -1 } }) do
                local gx, gz = to.X + o[1] * d, to.Z + o[2] * d
                if math.abs(gx) <= RELOCATE_LIMIT + 1 and math.abs(gz) <= RELOCATE_LIMIT + 1 then
                    local hit = false
                    for _, q in ipairs(Workspace:GetPartBoundsInBox(CFrame.new(gx, 2.6, gz), Vector3.new(2.4, 4.8, 2.4), op)) do
                        if q:IsA("BasePart") and q.CanCollide and not isCharacterPart(q) then hit = true break end
                    end
                    if not hit and hrp then
                        local dist = (Vector3.new(gx, hrp.Position.Y, gz) - hrp.Position).Magnitude
                        if dist < bestDist then best, bestDist = Vector3.new(gx, hrp.Position.Y, gz), dist end
                    end
                end
            end
            walkThen(player, "Relocate", best or approachGoalBounds(player, b, 1.6), function()
                relocate(player, inputData, "placing")
            end)
            return
        end
    end
    place(part, cf)
    setResult(player, "RelocateDone:" .. part.Name .. ":" .. round(to.X, 1) .. ":" .. round(to.Z, 1) .. ":" .. tostring(turn ~= 0))
end
snowHooks.relocate = function(player, inputData)
    relocate(player, inputData, nil)
end

-- ベンチの座面が、残したときより高くなっていたら（作りを変えて起動し直したとき）、載っていた物を同じ分だけ持ち上げる。
-- しないと、載っていた物がベンチに埋まって戻る。持ち上げた並びは新しい高さと一緒に残るので、次の起動ではもう動かない。
-- 高さの記録が無いのは 2026-12-25 より前の並びで、そのときの座面は 0.9。雪玉と雪だるまは別に残しているので、ここでは動かさない。
local function raiseThingsOnBench(bench, savedTop)
    local old = tonumber(savedTop) or 0.9
    local up = bench.Position.Y + bench.Size.Y / 2 - old
    if up < 0.01 then return end
    -- 座面にじかに載っている物から始めて、その上に載っている物を順にたどり、まとめて持ち上げる
    local rest, up_ = {}, {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part ~= bench and savedObject(part) then
            local b = boundsOf({ part })
            local at = bench.CFrame:PointToObjectSpace(part.Position)
            if math.abs(at.X) <= bench.Size.X / 2 and math.abs(at.Z) <= bench.Size.Z / 2 and math.abs(b.minY - old) < 0.15 then
                table.insert(up_, { part = part, b = b })
            else
                table.insert(rest, { part = part, b = b })
            end
        end
    end
    local n = 1
    while up_[n] do
        local a = up_[n].b
        for k = #rest, 1, -1 do
            local b = rest[k].b
            if math.abs(b.minY - a.maxY) < 0.15 and b.minX < a.maxX and b.maxX > a.minX and b.minZ < a.maxZ and b.maxZ > a.minZ then
                table.insert(up_, table.remove(rest, k))
            end
        end
        n = n + 1
    end
    for _, u in ipairs(up_) do u.part.CFrame = u.part.CFrame + Vector3.new(0, up, 0) end
end

-- 家の横の足場の木箱（CR_Step*）が、前の家の軒に合わせた最初の場所のままなら、いまの軒に合わせてずらす。動かしてあった木箱はそのまま。
-- 軒の記録が無いのは 2026-12-25 に家を大きくする前の並びで、そのときの軒先は 5.35
local function moveClimbCrates(savedEave)
    local was, now = tonumber(savedEave) or 5.35, HOUSE.x + HOUSE.eave
    if math.abs(now - was) < 0.01 then return end
    local s = 1.5
    local spots = { CR_Step1 = { 16.6 - s - 0.02, s / 2 }, CR_Step2a = { 16.6, s / 2 }, CR_Step2b = { 16.6, s * 1.5 } }
    local list = {}
    for name, at in pairs(spots) do
        local part = findWorkspaceChild(name)
        if not part then return end
        local p = part.Position
        if math.abs(p.X - (was + 1.95)) > 0.1 or math.abs(p.Z - at[1]) > 0.1 or math.abs(p.Y - at[2]) > 0.15 then return end
        table.insert(list, part)
    end
    -- 木箱の上に載っている物も、一緒にずらす（木箱の真上にある物。積み重ねてあっても、まとめて）
    for _, part in ipairs(Workspace:GetChildren()) do
        if savedObject(part) and not spots[part.Name] then
            local p = part.Position
            local on2 = math.abs(p.X - (was + 1.95)) < s / 2 + 0.2 and math.abs(p.Z - 16.6) < s / 2 + 0.2 and p.Y > s * 2 - 0.1
            local on1 = math.abs(p.X - (was + 1.95)) < s / 2 + 0.2 and math.abs(p.Z - (16.6 - s - 0.02)) < s / 2 + 0.2 and p.Y > s - 0.1
            if on1 or on2 then table.insert(list, part) end
        end
    end
    for _, part in ipairs(list) do part.CFrame = part.CFrame + Vector3.new(now - was, 0, 0) end
end

-- 西の通り道の脇の茂み（Bush_2）も、最初の場所のままなら、いまの通り道の端に合わせる。動かしてあったらそのまま
local function movedBush(p, savedGate)
    local was = tonumber(savedGate) or 8.5
    if type(p) ~= "table" or not tonumber(p[1]) or not tonumber(p[2]) then return p end
    if math.abs(tonumber(p[1]) - (was + 1)) > 0.05 or math.abs(tonumber(p[2]) - 8.6) > 0.05 then return p end
    return { HOUSE.gate + 1, p[2], p[3] }
end

-- 物置が、残したときより大きくなっていたら、背中（扉の反対）の壁が前と同じ所に来るようにずらす（柵にめり込まないように）。
-- 幅の記録が無いのは 2026-12-25 より前の並びで、そのときの幅は 3。もういまの最初の場所にあるときは動かさない（前の版に一度戻したあと）
local function keepShedBack(shed, savedWidth)
    local grown = shed.Size.X - (tonumber(savedWidth) or 3)
    if math.abs(grown) < 0.01 then return end
    if not tonumber(savedWidth) and math.abs(shed.Position.X - 16.8) < 0.05 and math.abs(shed.Position.Z + 2) < 0.05 then return end
    shed.CFrame = shed.CFrame * CFrame.new(-grown / 2, 0, 0)
end

-- 並びの保存と戻し（"objects" の extra.layout）。動かせる据え付けの物の、今の x・z・向き
objectsExtra.layout = {
    save = function()
        local out = { House = { r4(HOUSE.x + HOUSE.eave), r4(HOUSE.gate) } } -- 軒先と通り道の端の x（下の moveClimbCrates・movedBush）
        for _, part in ipairs(Workspace:GetChildren()) do
            -- 柚子の芽とひまわりと庭園灯は、それぞれの節が場所を残す
            if relocatable(part) and part:GetAttribute("RenderRole") ~= "GardenLamp" and part:GetAttribute("RenderRole") ~= "YuzuSprout" and part:GetAttribute("RenderRole") ~= "Sunflower" then
                out[part.Name] = { r4(part.Position.X), r4(part.Position.Z), r4(yawOf(part)) }
                -- ベンチは座面の高さも残す（下の raiseThingsOnBench）
                if part:GetAttribute("RenderRole") == "Bench" then out[part.Name][4] = r4(part.Position.Y + part.Size.Y / 2) end
                -- 物置は幅も残す（下の keepShedBack）
                if part:GetAttribute("RenderRole") == "Shed" then out[part.Name][4] = r4(part.Size.X) end
            end
        end
        return out
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        moveClimbCrates(type(v.House) == "table" and v.House[1] or nil)
        v.Bush_2 = movedBush(v.Bush_2, type(v.House) == "table" and v.House[2] or nil)
        for name, p in pairs(v) do
            local part = findWorkspaceChild(name)
            if relocatable(part) and type(p) == "table" and tonumber(p[1]) and tonumber(p[2]) then
                part.CFrame = CFrame.new(tonumber(p[1]), part.Position.Y, tonumber(p[2])) * CFrame.Angles(0, tonumber(p[3]) or 0, 0)
                if part:GetAttribute("RenderRole") == "Bench" then raiseThingsOnBench(part, p[4]) end
                if part:GetAttribute("RenderRole") == "Shed" then keepShedBack(part, p[4]) end
                moveRiders(part)
                -- 起動時に最初の場所から戻した分の「台の速さ」も残るので消す（上の settleStill）
                snowHooks.settleStill(part)
                for _, r in ipairs(riders(part)) do snowHooks.settleStill(r) end
            end
        end
    end,
}
end)()

--------------------------------------------------------------------------------
-- 物置（2026-11-07 カノン「物置が必要だね」）
--------------------------------------------------------------------------------
-- 柵の内側の西の端（x の大きい側）に物置（Shed）を置く。中には積み木・木箱・ボールが入っていて、TakeOut で出して手に持ち、
-- PutAway で持っている物をしまう。中の数には限りがあり、出すと減り、庭の物をしまうと増える
-- （庭が物で埋まらないように。数の決まりは物置の中身として見せ、柚月の行動の回数としては見せない）。
-- 物置も模様替え（Relocate）で動かせる。中の数は保存庫の "objects" の extra.shed に残る。
;(function()
placeStatic("Shed", Vector3.new(4.4, 5.8, 5.6), Vector3.new(16.8, 2.9, -2), "Shed", Color3.fromRGB(232, 211, 176))

local shedStock = { Block = 24, Crate = 6, Ball = 3, Bucket = 3, NestBox = 2 } -- 最初に入っている数（バケツは 2026-11-12・巣箱は 2026-11-22）
-- ろうそく（Candle）は数を持たない: 氷の殻の中に入ると拾えなくなるので、数を減らすと「出せない」行き止まりができるため
local KIND = { Block = "Block", block = "Block", ["積み木"] = "Block", Crate = "Crate", crate = "Crate", ["木箱"] = "Crate",
    Ball = "Ball", ball = "Ball", ["ボール"] = "Ball", Bucket = "Bucket", bucket = "Bucket", ["バケツ"] = "Bucket",
    Candle = "Candle", candle = "Candle", ["ろうそく"] = "Candle", ["キャンドル"] = "Candle",
    Seeds = "Seeds", seeds = "Seeds", Seed = "Seeds", seed = "Seeds", ["種"] = "Seeds", ["ひまわりの種"] = "Seeds",
    NestBox = "NestBox", nestbox = "NestBox", Nestbox = "NestBox", ["巣箱"] = "NestBox",
    AsagaoSeeds = "AsagaoSeeds", asagaoseeds = "AsagaoSeeds", Asagaoseeds = "AsagaoSeeds", ["朝顔の種"] = "AsagaoSeeds",
    PumpkinSeeds = "PumpkinSeeds", pumpkinseeds = "PumpkinSeeds", Pumpkinseeds = "PumpkinSeeds", ["かぼちゃの種"] = "PumpkinSeeds" }
-- 数を持たない物（ろうそく・ひまわりの種）。種は動物に食べられて減る物なので、数を持たせると「出せない」行き止まりができる
local UNCOUNTED = { Candle = true, Seeds = true, AsagaoSeeds = true, PumpkinSeeds = true } -- 朝顔の種・かぼちゃの種は「畑と種まき」の節
local JA = { Block = "積み木", Crate = "木箱", Ball = "ボール" }
local BLOCK_COLORS = { "Pink", "Mint", "Sky", "Cream" }
local colorTurn = 0
local SHED_REACH = 3 -- 物置の縁からこの距離まで近づけば、出し入れできる

snowHooks.shedDescription = function()
    return "物置。中に 積み木 " .. shedStock.Block .. " 個・木箱 " .. shedStock.Crate .. " 個・ボール " .. shedStock.Ball
        .. " 個・バケツ " .. shedStock.Bucket .. " 個・巣箱 " .. shedStock.NestBox
        .. " 個と、ろうそく・ひまわりの種・朝顔の種・かぼちゃの種が入っている。TakeOut で出して手に持つ・PutAway で持っている物をしまう。Relocate で場所を変えられる。"
end

local function shedPart()
    return findWorkspaceChild("Shed")
end

local function nearShed(player, shed)
    local hx, _, hz = halfExtents(shed)
    return canReach(player, shed.Position, math.max(hx, hz) + SHED_REACH)
end

-- 物置から出す物の名前（今ある名前の続きの番号）
local function nextName(prefix)
    local n = 0
    for _, child in ipairs(Workspace:GetChildren()) do
        local k = tonumber(string.match(child.Name, "^" .. prefix .. "(%d+)$"))
        if k and k > n then n = k end
    end
    return prefix .. (n + 1)
end

-- しまえる物の種類（積み木・木箱・ボール・バケツ・ろうそく）。ほかは nil
local function kindOf(part)
    local role = part:GetAttribute("RenderRole")
    if role == "PickupObject" then return "Block" end
    if role == "Crate" then return "Crate" end
    if role == "Ball" then return "Ball" end
    if role == "Bucket" then return "Bucket" end
    if role == "Candle" then return "Candle" end
    if role == "Seeds" then return "Seeds" end
    if role == "NestBox" then return "NestBox" end
    if role == "AsagaoSeeds" or role == "PumpkinSeeds" then return role end
    return nil
end

local function takeOut(player, inputData, walked)
    if heldBlocksByPlayer[player] then
        setResult(player, "TakeOutFailed:Holding")
        return
    end
    local raw = type(inputData) == "table" and (inputData.what or inputData.kind) or nil
    local what = KIND[tostring(raw or "")]
    if not what then
        setResult(player, "TakeOutFailed:UnknownWhat")
        return
    end
    local shed = shedPart()
    if not shed then
        setResult(player, "TakeOutFailed:NoShed")
        return
    end
    if not nearShed(player, shed) then
        if walked then
            setResult(player, "TakeOutFailed:OutOfRange")
            return
        end
        walkThen(player, "TakeOut", approachGoal(player, { shed }, 0.5), function()
            takeOut(player, inputData, true)
        end)
        return
    end
    if not UNCOUNTED[what] and (shedStock[what] or 0) <= 0 then
        setResult(player, "TakeOutFailed:Empty:" .. what)
        return
    end
    local hrp = getHumanoidRootPart(player)
    local at = (hrp and hrp.Position or shed.Position) + Vector3.new(0, 1, 0)
    local obj
    if what == "Block" then
        local color = type(inputData.color) == "string" and blockColors[inputData.color] and inputData.color or nil
        if not color then
            colorTurn = colorTurn % #BLOCK_COLORS + 1
            color = BLOCK_COLORS[colorTurn]
        end
        obj = createBlock(nextName("Block_"), at, color)
    elseif what == "Crate" then
        obj = createCrate(nextName("CR_Box_"), 1.5, at, 1000)
    elseif what == "Bucket" then
        obj = snowHooks.createBucket(nextName("Bucket_"), at)
    elseif what == "Candle" then
        obj = snowHooks.createCandle(nextName("Candle_"), at)
    elseif what == "Seeds" then
        obj = snowHooks.createSeeds(nextName("Seeds_"), at)
    elseif what == "AsagaoSeeds" or what == "PumpkinSeeds" then
        obj = fruitHooks.createFieldSeeds(nextName(what .. "_"), at, what)
    elseif what == "NestBox" then
        obj = snowHooks.createNestBox(nextName("NestBox_"), at)
        if snowHooks.nest then snowHooks.nest.unshelve(obj) end
    else
        obj = createBall(nextName("Ball_"), at)
    end
    if UNCOUNTED[what] then
        takeBlock(player, obj)
        setResult(player, "TakeOutDone:" .. obj.Name .. ":" .. what)
        return
    end
    shedStock[what] = shedStock[what] - 1
    takeBlock(player, obj)
    setResult(player, "TakeOutDone:" .. obj.Name .. ":" .. what .. ":" .. shedStock[what])
end

local function putAway(player, inputData, walked)
    local held = heldBlocksByPlayer[player]
    local want = type(inputData) == "table" and inputData.name ~= nil and tostring(inputData.name) or nil
    if not held then
        setResult(player, want and ("PutAwayFailed:NotHolding:" .. want) or "PutAwayFailed:EmptyHands")
        return
    end
    if want and held.Name ~= want then
        setResult(player, "PutAwayFailed:NotHolding:" .. want)
        return
    end
    local what = kindOf(held)
    if not what then
        setResult(player, "PutAwayFailed:NotForShed:" .. held.Name)
        return
    end
    local shed = shedPart()
    if not shed then
        setResult(player, "PutAwayFailed:NoShed")
        return
    end
    if not nearShed(player, shed) then
        if walked then
            setResult(player, "PutAwayFailed:OutOfRange")
            return
        end
        walkThen(player, "PutAway", approachGoal(player, { shed }, 0.5), function()
            putAway(player, inputData, true)
        end)
        return
    end
    local name = held.Name
    if what == "NestBox" and snowHooks.nest then
        snowHooks.nest.shelve(held) -- 巣立ちの記録は、次に出した巣箱に付いて戻る（「巣箱」の節）
    end
    destroyBlock(held) -- 手から離して片付ける（保存庫の物の一覧からも消える）
    if UNCOUNTED[what] then
        setResult(player, "PutAwayDone:" .. name .. ":" .. what)
        return
    end
    shedStock[what] = (shedStock[what] or 0) + 1
    setResult(player, "PutAwayDone:" .. name .. ":" .. what .. ":" .. shedStock[what])
end

snowHooks.takeOut = function(player, inputData)
    takeOut(player, inputData, false)
end
snowHooks.putAway = function(player, inputData)
    putAway(player, inputData, false)
end

-- 中の数の保存と戻し
objectsExtra.shed = {
    save = function()
        local out = {}
        for k, n in pairs(shedStock) do out[k] = n end
        return out
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        for k in pairs(shedStock) do
            local n = tonumber(v[k])
            if n and n >= 0 then shedStock[k] = math.floor(n) end
        end
    end,
}
end)()

--------------------------------------------------------------------------------
-- 餌台とひまわりの種（2026-11-13 カノン「置いた物に動物が関わる」「とりあえずひまわりの種で」「餌で訪れを増やしていい」）
--------------------------------------------------------------------------------
-- 庭に餌台（FeedTable）を 1 つ置く。物置から出したひまわりの種（Seeds_N）を上に置くと、庭に来たリスとシジュウカラが食べていく
-- （食べる動きは「庭に来る動物」の節。シマエナガは虫や樹液を食べる鳥なので、種は食べない。キツネは柵の外のまま。
--   柚子の実は餌にしない: リスは酸っぱい柑橘を食べないため＝カノン）。
-- - 「置いた物は、次に来たときも同じ場所にある」の約束の、ただ一つの例外: 動物が食べるのは、**餌台の上にある種だけ**。
--   地面やほかの物の上に置いた種は、ほかの物と同じで、そのまま残る。
-- - 柚月が読む文に、空の餌台のことは書かない（「入れなければ」と思わせない）。書くのは、置いてある種と、食べたあとの殻だけ。
--   種が無くても、動物は今までどおり来る。
-- - 種は数を持たない（ろうそくと同じ。食べられて減る物なので、数を持たせると「出せない」行き止まりができる）。
-- - 餌台も模様替え（Relocate）で動かせる。上の種は一緒に動く。
;(function()
local TABLE_SIZE = Vector3.new(1.6, 1.3, 1.6)
local SEED_SIZE = Vector3.new(0.7, 0.24, 0.7)
local HUSK_DAYS = 3 -- 食べたあとの殻が残る日数（本物の日数）
local husksAt = nil -- 最後に食べ終わった時刻（os.time）。nil なら殻は無い
-- 動物が食べた種の名前（新しい順に 8 つまで）。餌台の属性 Eaten に載せる。
-- 道具の側（programs/garden/_look.py）は、消えた種がここにあるときだけ「動物が食べました」と書く
-- （同じ間に物置へしまった物と取り違えないように）。同じ名前の種を新しく出したら、その名前は外す
local eatenNames = {}

-- 置き場は、家の正面から見える芝生の真ん中寄り（2026-11-13 の柚月の庭で、物の無い所）
placeStatic("FeedTable", TABLE_SIZE, Vector3.new(-2, TABLE_SIZE.Y / 2, -14.5), "FeedTable", Color3.fromRGB(205, 158, 108))

local function tablePart()
    return findWorkspaceChild("FeedTable")
end

local function createSeeds(name, pos)
    -- 同じ名前の種を新しく出したら、「食べた種」の名前から外して、餌台の属性 Eaten もその場で書き直す
    -- （書き直しを次の見回りまで待つと、そのあいだに物置へしまった新しい種が「食べました」と書かれる）
    for i = #eatenNames, 1, -1 do
        if eatenNames[i] == name then table.remove(eatenNames, i) end
    end
    local t0 = findWorkspaceChild("FeedTable")
    if t0 then t0:SetAttribute("Eaten", table.concat(eatenNames, ",")) end
    local p = Instance.new("Part")
    p.Name = name
    p.Size = SEED_SIZE
    p.Position = pos
    p.Anchored = false
    p.Material = Enum.Material.SmoothPlastic
    p.Color = Color3.fromRGB(74, 66, 60)
    p.CustomPhysicalProperties = PhysicalProperties.new(1.2, 0.95, 0.0, 1.0, 1.0)
    setPickupMetadata(p, "Seed", "Seeds")
    p.Parent = Workspace
    trackedBlocks[p] = true
    return p
end
snowHooks.createSeeds = createSeeds

local function heldNow(part)
    for _, hb in pairs(heldBlocksByPlayer) do
        if hb == part then return true end
    end
    return false
end

-- 餌台の上にある種（手に持っている物・家の中の物は数えない）。名前の順。
-- 動物が食べてよいのは、餌台の上の種だけ（「置いた物はそのまま」の約束の、ただ一つの例外）。だから、**迷うときは「数えない」側に倒す**。
-- 数えるのは、真ん中が盆の上にあって、下に「種でない物」も「数えなかった種」も無い種（盆にじかに置いた種と、その上に重ねた種）。
-- - 「下にある」は、相手の真ん中が自分の真ん中より低く、上から見た箱（回転を見ない Size）が少しでも重なっていること。余白は取らない。
--   真ん中が外れていても・2 つにまたがっていても・わずかに掛かっているだけでも、その物に支えられているかもしれないので数えない。
-- - 「種でない物」は、盆からはみ出して置いた物・盆の横に置いた背の高い物（木箱など）も含めて見る。
-- - 真ん中が盆の外にある種は数えない。その種に重ねた種も数えない。
-- - 種の傾きは問わない（下の面の高さではなく、真ん中どうしの上下で見る）。
-- 横に並んでいるだけの物は箱が重ならない。盆にじかに置いた種の真ん中（盆から 0.12）より低い所に真ん中がある物は薄い物だけなので、
-- 盆に並べた積み木（真ん中は盆から 0.4）が、盆の上の種を数えなくすることは無い
-- - ただ一つの例外は、盆にじかに載っている柚子の実（YUZU_ON_TRAY）。その上の種は数える（2026-12-19 カノン了承）。
--   12/5 に、置く道具が「on に Yuzu_10 を指すと、その上に置けます」と案内し、柚月がそのとおり柚子の上に種を置いたのに、
--   ここで数えなかったため、2 週間、種が食べられず、種がある日だけの訪れも起きなかった。
local SEEDS_MAX_UP = 3 -- 盆の上の面から、この高さまでを見る（平らに重ねて 12 個ぶん）
local YUZU_ON_TRAY = 0.08 -- 柚子の下の面と盆の上の面の差がこの内なら、盆にじかに載っている柚子と見る
local SUPPORT_GAP = 0.12 -- 食べてよい種: 下の面と、支える物の上の面の差がこの内（宙にある種は選ばない）

-- 上から見た箱（回転を見ない Size）が少しでも重なるか。余白は取らない
local function overlapXZ(a, aSize, b, bSize)
    return math.abs(a.X - b.X) < (aSize.X + bSize.X) / 2 and math.abs(a.Z - b.Z) < (aSize.Z + bSize.Z) / 2
end

-- 物 o が、真ん中 pos・大きさ size の種の上に載っているか（食べると o が落ちるか）。
-- o の下の面と横の広がりは回転を見る（横倒しのつららなど）。横の広がりは Size と回転後の大きい方で見る（迷うときは「載っている」側）
-- 回転を見た半分の大きさ（球は回しても同じ）
local function halfOf(o)
    if o.Shape == Enum.PartType.Ball then return o.Size.X / 2, o.Size.Y / 2, o.Size.Z / 2 end
    return halfExtents(o)
end

-- 上から見た広がり（Size と回転後の大きい方。迷うときは「重なる」側）
local function spanOf(o)
    local hx, _, hz = halfOf(o)
    return Vector3.new(math.max(o.Size.X, hx * 2), 0, math.max(o.Size.Z, hz * 2))
end

-- 載っている・寄りかかっている: 上の面が種の真ん中より高く、上から見た広がりが重なる物。
-- 下の面では見ない（片端を盆に、反対の端を種の縁に掛けて斜めに寄りかかった物は、下の面が盆の高さになる。Codex 4 巡目）。
-- 真ん中が種より低い物は、もともと「下にある物」として種を数えない側で見ている
local function restsOn(o, pos, size)
    local _, hy = halfOf(o)
    if o.Position.Y + hy <= pos.Y then return false end
    return overlapXZ(pos, size, o.Position, spanOf(o))
end

-- 置く予定の向き cf での、上から見た広がり（spanOf と同じ見方）
local function spanAt(cf, size)
    local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
    local hx = (math.abs(r.X) * size.X + math.abs(u.X) * size.Y + math.abs(l.X) * size.Z) / 2
    local hz = (math.abs(r.Z) * size.X + math.abs(u.Z) * size.Y + math.abs(l.Z) * size.Z) / 2
    return Vector3.new(math.max(size.X, hx * 2), 0, math.max(size.Z, hz * 2))
end

-- 盆の上と、そのまわりを一度に見る（数える・食べる・置く先を探す・模様替えで運ぶ、が同じ見方を使う）。
-- 返す表: t・top・reachX・reachZ・seeds（{part, inside}。低い順）・others（種でない物）・trayYuzu（盆にじかに載っている柚子 → true）・
--   counted（数える種 → true）・notOnTable（数えなかった種の並び）
local function scanTray()
    local t = tablePart()
    if not t then return nil end
    local s = { t = t, top = t.Position.Y + t.Size.Y / 2, seeds = {}, others = {}, trayYuzu = {}, counted = {}, notOnTable = {} }
    s.reachX, s.reachZ = t.Size.X / 2 + 0.1, t.Size.Z / 2 + 0.1 -- 種の真ん中が、盆の真ん中からここまでにあれば「盆の上」
    local top = s.top
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part ~= t then
            local dx, dz = math.abs(part.Position.X - t.Position.X), math.abs(part.Position.Z - t.Position.Z)
            -- 盆の上の種に、箱が掛かり得る所にある物（盆の上の種の箱は、盆の真ん中から reach + 種の半分まで）で、上の面が盆より高い物。
            -- 大きさは回転を見た広がりと上下の半分も含める（横に寝かせた長いつららの先が、盆の縁の種に掛かることがある。Codex 5 巡目）
            local sp = spanOf(part)
            local _, hy = halfOf(part)
            if part.Position.Y + math.max(part.Size.Y / 2, hy) > top and part.Position.Y <= top + SEEDS_MAX_UP + 1
                and dx < s.reachX + SEED_SIZE.X / 2 + sp.X / 2 and dz < s.reachZ + SEED_SIZE.Z / 2 + sp.Z / 2 then
                local role = part:GetAttribute("RenderRole")
                if role == "Seeds" then
                    if part:GetAttribute("AtHome") ~= true and not heldNow(part) then
                        table.insert(s.seeds, {
                            part = part,
                            inside = dx <= s.reachX and dz <= s.reachZ and part.Position.Y > top and part.Position.Y <= top + SEEDS_MAX_UP,
                        })
                    end
                elseif role ~= "Animal" and part.CanCollide and not heldNow(part) and not isCharacterPart(part) then
                    -- 盆にじかに載っている柚子の実は、下にあっても数える妨げにしない（2026-12-19 カノン了承）。
                    -- 柚子の上の種が食べられても、消えるのは種だけで、柚子はそのまま残るため。
                    -- 盆にじかに載っているかは、真ん中が盆の上にあって、下の面が盆の上の面にほぼ接していることで見る
                    if role == "Yuzu" and part:GetAttribute("AtHome") ~= true and dx <= s.reachX and dz <= s.reachZ
                        and math.abs((part.Position.Y - part.Size.Y / 2) - top) <= YUZU_ON_TRAY then
                        s.trayYuzu[part] = true
                    else
                        table.insert(s.others, part) -- 盆の上・盆のそばにある、種でない物
                    end
                end
            end
        end
    end
    -- 下にあるか: 相手の真ん中が自分の真ん中より低く、上から見た箱が重なる
    local function underneath(seed, o)
        return o.Position.Y < seed.Position.Y and overlapXZ(seed.Position, seed.Size, o.Position, o.Size)
    end
    -- 低い種から順に見る
    table.sort(s.seeds, function(a, b) return a.part.Position.Y < b.part.Position.Y end)
    for _, sd in ipairs(s.seeds) do
        local blocked = not sd.inside
        if not blocked then
            for _, o in ipairs(s.others) do
                if underneath(sd.part, o) then blocked = true break end
            end
        end
        if not blocked then
            for _, o in ipairs(s.notOnTable) do
                if underneath(sd.part, o) then blocked = true break end
            end
        end
        if blocked then table.insert(s.notOnTable, sd.part) else s.counted[sd.part] = true end
    end
    -- 上に物が載っている種は、食べると上の物が落ちるので数えない（「置いた物はそのまま」の約束。Codex 2026-12-19）。
    -- 上に載っている: 相手の下の面が自分の真ん中より高く、上から見た箱が重なる。種でない物・数えなかった種・数えない種が載っていれば、
    -- その下の種も順に数えない（高い種から見る）。数える種だけが載っている種は数える（上の種から順に食べる）
    -- pinnedBy: 上に載っていて数えなくした物（種でない物ならその物・数えない種なら false）。説明文が理由を書くのに使う
    s.pinnedBy = {}
    for i = #s.seeds, 1, -1 do
        local p = s.seeds[i].part
        if s.counted[p] then
            -- 載っている物を全部数える。原因が持てる物一つだけのときだけ、説明文にその名前を出す（Codex 3 巡目）
            local causes, bySeed = {}, false
            local span = spanOf(p) -- 種の側も、回した種の広がりで見る（迷うときは「載っている」側）
            for _, o in ipairs(s.others) do
                if restsOn(o, p.Position, span) then table.insert(causes, o) end
            end
            for j = i + 1, #s.seeds do
                local q = s.seeds[j].part
                if not s.counted[q] and restsOn(q, p.Position, span) then bySeed = true end
            end
            if #causes > 0 or bySeed then
                s.counted[p] = nil
                s.pinnedBy[p] = (#causes == 1 and not bySeed) and causes[1] or false
            end
        end
    end
    return s
end

-- 餌台の上にある種（手に持っている物・家の中の物は数えない）。名前の順。
local function seedsOnTable()
    local list = {}
    local s = scanTray()
    if not s then return list end
    for _, sd in ipairs(s.seeds) do
        if s.counted[sd.part] then table.insert(list, sd.part) end
    end
    table.sort(list, function(a, b) return a.Name < b.Name end)
    return list
end

-- いま食べてよい種: 数える種のうち、上にほかの種が載っていない種（重ねた種は上から食べる）。名前の順
local function edibleSeeds()
    local list = {}
    local s = scanTray()
    if not s then return list end
    for i, sd in ipairs(s.seeds) do
        local p = sd.part
        -- 置いている途中（当たり判定を外して運んでいる）・投げられて飛んでいる・転がっている種は、食べる先に選ばない
        local moving = p.CanCollide == false or p.AssemblyLinearVelocity.Magnitude > 0.5
        -- 下の面が、盆・盆にじかに載った柚子・種のどれかの上の面に接している種だけ（宙にある種は選ばない。Codex 3 巡目）
        local supported = false
        if s.counted[p] and not moving then
            local _, hy = halfOf(p)
            local bottom = p.Position.Y - hy
            local span = spanOf(p)
            supported = math.abs(bottom - s.top) <= SUPPORT_GAP
            if not supported then
                for y in pairs(s.trayYuzu) do
                    if overlapXZ(p.Position, span, y.Position, y.Size) and math.abs(bottom - (y.Position.Y + y.Size.Y / 2)) <= SUPPORT_GAP then
                        supported = true
                        break
                    end
                end
            end
            if not supported then
                -- 支えは、数えない種（上に物が載って数えなくなった下の段など）でもよい。上の段を食べても下の段は動かない（Codex 6 巡目）
                for _, sd2 in ipairs(s.seeds) do
                    local q = sd2.part
                    if q ~= p and overlapXZ(p.Position, span, q.Position, spanOf(q)) then
                        local _, qy = halfOf(q)
                        if math.abs(bottom - (q.Position.Y + qy)) <= SUPPORT_GAP then
                            supported = true
                            break
                        end
                    end
                end
            end
        end
        if supported then
            local covered = false
            for j = i + 1, #s.seeds do
                local q = s.seeds[j].part
                if restsOn(q, p.Position, spanOf(p)) then -- 上に種が載っている（その種から先に食べる）
                    covered = true
                    break
                end
            end
            if not covered then table.insert(list, p) end
        end
    end
    table.sort(list, function(a, b) return a.Name < b.Name end)
    return list
end

-- 種をこの位置（真ん中）に置いたら、数える種になるか（置く先を探すときに使う。数える側と同じ見方）
-- span は、置いたあとの数える側（spanOf）と同じ、置く向きでの広がり。上に載る・寄りかかる物はこれで見る（Codex 4 巡目）
local function countsAt(s, pos, size, span)
    span = span or size
    local t = s.t
    local dx, dz = math.abs(pos.X - t.Position.X), math.abs(pos.Z - t.Position.Z)
    if not (dx <= s.reachX and dz <= s.reachZ and pos.Y > s.top and pos.Y <= s.top + SEEDS_MAX_UP) then return false end
    for _, o in ipairs(s.others) do
        if o.Position.Y < pos.Y and overlapXZ(pos, size, o.Position, o.Size) then return false end
    end
    for _, o in ipairs(s.notOnTable) do
        if o.Position.Y < pos.Y and overlapXZ(pos, size, o.Position, o.Size) then return false end
    end
    for _, sd in ipairs(s.seeds) do
        -- 数える種でも、上に物が載っていて数えなくなった種の上は避ける
        if not s.counted[sd.part] and sd.part.Position.Y < pos.Y and overlapXZ(pos, size, sd.part.Position, sd.part.Size) then return false end
        -- 上に張り出した種（数えない種）があれば、置いたあとに数えなくなる
        if not s.counted[sd.part] and restsOn(sd.part, pos, span) then return false end
    end
    -- 上に張り出した物があれば、置いたあとに数えなくなる（数える側と同じ見方。Codex 2 巡目）
    for _, o in ipairs(s.others) do
        if restsOn(o, pos, span) then return false end
    end
    return true
end

-- その向きで置いたときに、体以外の物・体に当たるか（positionOccupied は最初の一つしか返さないので、最後まで見る）
local function hitsAt(player, cf, block)
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { heldBlocksByPlayer[player] }
    local probe = Instance.new("Part")
    probe.Size = block.Size
    probe.CFrame = cf
    probe.Shape = block.Shape
    local hits = Workspace:GetPartsInPart(probe, params)
    probe:Destroy()
    local other, body = false, false
    for _, hit in ipairs(hits) do
        if hit:IsA("Part") then
            if player.Character and hit.Parent == player.Character then body = true else other = true end
        end
    end
    return other, body
end

local function husksNow()
    return husksAt ~= nil and os.time() - husksAt < HUSK_DAYS * 86400
end

-- 餌台の属性（絵と説明が読む）を、いまの様子に合わせる
local function refresh()
    local t = tablePart()
    if not t then return end
    local n = #seedsOnTable()
    if t:GetAttribute("Seeds") ~= n then t:SetAttribute("Seeds", n) end
    local h = husksNow()
    if t:GetAttribute("Husks") ~= h then t:SetAttribute("Husks", h) end
    local e = table.concat(eatenNames, ",")
    if t:GetAttribute("Eaten") ~= e then t:SetAttribute("Eaten", e) end
end

-- 種を Place の on で餌台に置く先（2026-12-19）。盆の真ん中が空いていれば真ん中、ふさがっていれば盆の上の空いた所。
-- 前は盆の真ん中しか見なかったので、柚子がひとつ載っているだけで断り、「その物の上に置けます」と案内していた。
-- 空いた所は、盆の真ん中から近い順に探す（種の真ん中は盆の上。縁から少しはみ出すのは 0.15 まで）。
-- 置いて「数える種」になる所だけを選ぶ（countsAt。数える側と同じ見方）。rotation を指したときは、その向きで重なりを見る。
-- 体だけが重なっている所しか無ければ、その所を返す（置く側が一歩下がってから置き直す）。
-- 種と餌台の組み合わせでなければ nil（ふつうに上へ置く）。空いた所が無ければ nil, "FeedFull:<重ねられる物>:<盆の上の持てる物>"
local FEED_SPOT_MAX = 0.6 -- 盆の真ん中から、種の真ん中をずらしてよい距離（盆の半分は 0.8・種の半分は 0.35）
local FEED_SPOT_STEP = 0.05
local feedSpots = nil -- 探す順（真ん中から近い順）。一度だけ作る
snowHooks.feederTarget = function(player, block, part, inputData)
    local t = tablePart()
    if not t or part ~= t or block:GetAttribute("RenderRole") ~= "Seeds" then return nil end
    local s = scanTray()
    if not s then return nil end
    local rot = CFrame.Angles(0, yawOf(t), 0)
    local rotation = type(inputData) == "table" and inputData.rotation or nil
    local function frameAt(q)
        local p = q + Vector3.new(0, PLACE_LIFT, 0)
        if rotation ~= nil then return getTargetPlacementCFrame(block, p, rotation) end
        return CFrame.new(p) * rot
    end
    if not frameAt(t.Position) then return nil end -- rotation が読めない: ふつうの置き方へ回す（InvalidRotation の文が出る）
    if not feedSpots then
        feedSpots = {}
        local n = math.floor(FEED_SPOT_MAX / FEED_SPOT_STEP + 0.5)
        for i = -n, n do
            for j = -n, n do
                local ox, oz = i * FEED_SPOT_STEP, j * FEED_SPOT_STEP
                table.insert(feedSpots, { ox, oz, ox * ox + oz * oz })
            end
        end
        table.sort(feedSpots, function(a, b)
            if a[3] ~= b[3] then return a[3] < b[3] end
            if a[1] ~= b[1] then return a[1] < b[1] end
            return a[2] < b[2]
        end)
    end
    local right, look = rot.RightVector, rot.LookVector
    -- 置く高さは、置く向きでの上下の半分（rotation で傾けたときも盆にめり込まないように。Codex 2 巡目）
    local f0 = frameAt(Vector3.new(0, 0, 0))
    local sz = block.Size
    local half = (math.abs(f0.RightVector.Y) * sz.X + math.abs(f0.UpVector.Y) * sz.Y + math.abs(f0.LookVector.Y) * sz.Z) / 2
    local y = s.top + half
    local near = boundsOf(partsOfNamed(t))
    local bodySpot = nil
    for _, sp in ipairs(feedSpots) do
        local q = Vector3.new(t.Position.X, y, t.Position.Z) + right * sp[1] + look * sp[2]
        local cfq = frameAt(q)
        if countsAt(s, q, block.Size, spanAt(cfq, block.Size)) then
            local other, body = hitsAt(player, cfq, block)
            if not other and not body then return q, rot, near end
            if body and not other and not bodySpot then bodySpot = q end
        end
    end
    -- 体だけが重なっている所: その所を返す（置く側が一歩下がってから置き直す）
    if bodySpot then return bodySpot, rot, near end
    -- 空いた所が無い: 上に重ねて置けて、置けば数える種になる物（いま食べてよい種か、盆にじかに載っている柚子）を一つ探す。
    -- 重ねる先は、ふつうの on と同じ所（その物の真ん中の上）で、空いていて数える所だけ
    local cands = edibleSeeds()
    local yz = {}
    for p in pairs(s.trayYuzu) do table.insert(yz, p) end
    table.sort(yz, function(a, b) return a.Name < b.Name end)
    for _, p in ipairs(yz) do table.insert(cands, p) end
    local stack = ""
    for _, p in ipairs(cands) do
        local parts = partsOfNamed(p)
        local b = boundsOf(parts)
        local topY = surfaceY(parts, p.Position.X, p.Position.Z, b.maxY + 2) or b.maxY
        local q = Vector3.new(p.Position.X, topY + block.Size.Y / 2, p.Position.Z)
        -- 案内は「on に X」だけなので、向きを書かずに重ねたとき（重ね先の向き）で確かめる。
        -- 今の Place に rotation があったときは、その向きでも確かめる（どちらで置いても数えるように。Codex 5 巡目）
        local function fits(cf)
            -- 体だけが重なっているのは、重ね先にしてよい（on で指せば、置く側が一歩下がってから置く）
            return cf ~= nil and countsAt(s, q, block.Size, spanAt(cf, block.Size)) and not hitsAt(player, cf, block)
        end
        local plain = CFrame.new(q + Vector3.new(0, PLACE_LIFT, 0)) * CFrame.Angles(0, yawOf(p), 0)
        if fits(plain) and (rotation == nil or fits(getTargetPlacementCFrame(block, q + Vector3.new(0, PLACE_LIFT, 0), rotation))) then
            stack = p.Name
            break
        end
    end
    -- 盆の上の、持てる物の名前（どけると空く物の手がかり）
    local names = {}
    for _, o in ipairs(s.others) do
        if o:GetAttribute("IsPickupObject") and math.abs(o.Position.X - t.Position.X) <= s.reachX
            and math.abs(o.Position.Z - t.Position.Z) <= s.reachZ then
            table.insert(names, o.Name)
        end
    end
    for _, sd in ipairs(s.seeds) do
        if sd.inside then table.insert(names, sd.part.Name) end
    end
    for _, p in ipairs(yz) do table.insert(names, p.Name) end
    table.sort(names)
    return nil, "FeedFull:" .. stack .. ":" .. table.concat(names, ",")
end

-- Place が「ふさがっている」で断ったとき、ふさいでいる物が餌台の盆の上の物で、持っているのが種か（文を餌台向けに替える）
snowHooks.onFeedTray = function(name)
    local s = scanTray()
    local o = s and findWorkspaceChild(name)
    if not o then return false end
    return math.abs(o.Position.X - s.t.Position.X) <= s.reachX and math.abs(o.Position.Z - s.t.Position.Z) <= s.reachZ
        and o.Position.Y > s.top and o.Position.Y <= s.top + SEEDS_MAX_UP
end

-- 模様替えで餌台と一緒に運ぶ物: 数える種と、数える種を載せている柚子
local function carriedWithTable()
    local list = {}
    local s = scanTray()
    if not s then return list end
    local seen = {}
    for _, sd in ipairs(s.seeds) do
        local p = sd.part
        if s.counted[p] then
            table.insert(list, p)
            for y in pairs(s.trayYuzu) do
                if not seen[y] and y.Position.Y < p.Position.Y and overlapXZ(p.Position, p.Size, y.Position, y.Size) then
                    seen[y] = true
                    table.insert(list, y)
                end
            end
        end
    end
    return list
end

snowHooks.feeder = {
    table = tablePart,
    seeds = seedsOnTable,
    husks = husksNow,
    refresh = refresh,
    -- いま食べてよい種（重ねた種は上から。上に物が載っている種は数えない）
    edible = edibleSeeds,
    -- 模様替えで餌台と一緒に運ぶ物（数える種と、それを載せている柚子）
    carry = carriedWithTable,
    -- 動物が種をひとつ食べ終えた（「庭に来る動物」の節から呼ぶ）。消すのは、いま餌台の上にあって、上に何も載っていない種だけ
    eat = function(seed)
        for _, onTable in ipairs(edibleSeeds()) do
            if onTable == seed then
                table.insert(eatenNames, 1, seed.Name)
                -- 食べた種は少しこぼれる（「こぼれた種のひまわり」の節。こぼれた種は見えない）
                if fruitHooks.spillSeed then pcall(fruitHooks.spillSeed, seed.Name) end
                while #eatenNames > 8 do table.remove(eatenNames) end
                destroyBlock(seed)
                husksAt = os.time()
                refresh()
                return true
            end
        end
        return false
    end,
}

snowHooks.feederDescription = function(part)
    if part:GetAttribute("RenderRole") == "Seeds" then
        for _, onTable in ipairs(seedsOnTable()) do
            if onTable == part then
                return "ひまわりの種。餌台の上に置いてある。庭に来たリスや小鳥が食べていく。"
            end
        end
        -- 餌台の上にあるのに数えない種のうち、上に物が載っている種: 理由と、どうすれば食べていくかを書く
        -- （何も書かないと、置いたのに食べられない理由が分からない。2026-12-19）
        local s = scanTray()
        if s then
            for _, sd in ipairs(s.seeds) do
                if sd.part == part and sd.inside then
                    -- 下は大丈夫で、上に持てる物が一つ載っているだけ: その物をどければ数える（Codex 2 巡目: 理由は数えた側の記録から）
                    local o = s.pinnedBy[part]
                    if o and o:GetAttribute("IsPickupObject") then
                        return "ひまわりの種。餌台の上にある。上に " .. o.Name .. " が載っていて、庭に来たリスや小鳥はこの種に届かない。"
                            .. o.Name .. " を Pickup でどけると、食べていく。"
                    end
                    -- そのほか（下や上の物と重なっている）: 持って、餌台を指して置き直せば、数える所に置かれる
                    return "ひまわりの種。餌台の上にあるが、ほかの物と重なっていて、庭に来たリスや小鳥はこの種に届かない。"
                        .. "Pickup で持って、Place の on に FeedTable を指すと、餌台の上の、ほかの物と重ならない所に置き直せる。"
                end
            end
        end
        return "ひまわりの種。ひとつかみ分。持てる・置ける。餌台（FeedTable）の上に置くと、庭に来たリスや小鳥が食べていく。"
            .. "畑（Field）の上に置いておくと、暖かくなったころに芽を出す。"
    end
    local text = "餌台。"
    if #seedsOnTable() > 0 then
        text = text .. "ひまわりの種が置いてある。庭に来たリスや小鳥が食べていく。"
    else
        text = text .. "物置のひまわりの種（TakeOut の Seeds）を上に置くと、庭に来たリスや小鳥が食べていく。"
    end
    if husksNow() then text = text .. "食べたあとの種の殻が残っている。" end
    return text .. "Relocate で場所を変えられる。"
end

objectKinds.Seeds = {
    create = function(item, pos) return createSeeds(item.name, pos) end,
}
objectsExtra.feeder = {
    save = function()
        return { husksAt = husksAt }
    end,
    restore = function(v)
        if type(v) == "table" and tonumber(v.husksAt) then husksAt = tonumber(v.husksAt) end
    end,
}

task.spawn(function()
    while true do
        task.wait(3)
        pcall(refresh)
    end
end)
end)()

--------------------------------------------------------------------------------
-- こぼれた種のひまわり（2026-11-22 カノン「もう1年分作っちゃおう」「いいよ」。「置いておくと、天気と季節が仕上げる」の一つ目）
--------------------------------------------------------------------------------
-- 餌台で動物が種を食べると、少しこぼれる（こぼれた種は見えない）。こぼれた種は、次の 5月の終わりに、
-- 食べたときに餌台のあった場所のまわりで芽を出す。夏に咲き、秋に種を付け、枯れた茎で冬を越す。
-- 次の年の 4月10日から、雪が消えていれば茎は無くなり、落とした種をひとつ残す（その年も、そばでまた芽が出る）。
-- 段階は庭の場所の暦で決まる（株ごとに 0〜7 日遅らせる。属性 SunShift）。属性 SunStage に載せる（絵と説明が同じ値を見る）:
--   sprout 芽（5月25日〜）・young 苗（6月14日〜）・bud つぼみ（7月9日〜）・bloom 花（7月29日〜）・
--   seed 種（9月1日〜）・dry 枯れた茎（10月1日〜。次の春まで）
-- 芽が出るのは 5月25日〜7月8日の間（こぼれてから 7 日たった種だけ。これより後にこぼれた種は、次の年まで待つ）。
-- 遅く出た芽は、芽が出てからの日数で段階を抑える（出たその日に苗やつぼみにならないように）。
-- 一年に育つのは SUN_MAX 本まで。去年のひまわりが落とした種を先に数える（説明に「春にまた芽を出す」と書くので）。
-- 決まり:
-- - 柚月への説明（garden_help・API.md）には先に書かない。芽が出た日に、物の説明で初めて分かる。
-- - 種を置かなかった・あげなかったことは、どこにも書かない。ひまわりの無い庭は、今までどおり。
-- - 世話は要らない（水やり・期限は作らない）。当たり判定は無い（歩く道をふさがない）。Relocate で植え替えられる。
-- - 株と、まだ芽を出していない種は、"objects" の extra.sunflower に残す。
-- 確かめ用: DebugFruit {spill = 数}（餌台のまわりに、7 日たった種をこぼす）・{sunAge = 日}（株の芽が出た日をさかのぼらせる）
;(function()
local SUN_STAGES = { -- { 始まる日（年の何日目か）, 段階, 高さ }
    { 145, "sprout", 0.3 }, { 165, "young", 0.9 }, { 190, "bud", 1.7 },
    { 210, "bloom", 2.2 }, { 244, "seed", 2.2 }, { 274, "dry", 2.0 },
}
local SUN_SPROUT_UNTIL = 189 -- 7月8日。これより後は、次の年まで待つ
local SUN_AGE_CAP = { { 12, 1 }, { 30, 2 }, { 48, 3 } } -- 芽が出てからの日数がこれ未満なら、この段階まで
local SUN_OLD_DAYS = 270 -- 芽が出てからこの日数たった株は、去年の株（枯れた茎）
local SUN_CLEAR_FROM = 100 -- 4月10日。この日から、花が雪に隠れる積雪が無ければ、去年の茎を片付ける
local SUN_FORCE_DAYS = 330 -- 積雪が分からないままでも、ここまでたてば片付ける
local SUN_SPILL_WAIT = 7 * 86400
local SUN_MAX = 5
local SPILL_MAX = 12
local SUN_WIDTH = 0.3
local plants = {} -- 株 -> true
local spills = {} -- まだ芽を出していない種 { x, z, at, from = "feeder"/"self", key }
local counter = 0

local function hashOf(text)
    local h = 7
    for c in string.gmatch(tostring(text), ".") do h = (h * 31 + string.byte(c)) % 1000003 end
    return h
end

-- その場所の地面の高さ（芝生の上か、野原の上か）
local function groundAt(x, z)
    local lawn = findWorkspaceChild("Lawn")
    if lawn and math.abs(x - lawn.Position.X) <= lawn.Size.X / 2 and math.abs(z - lawn.Position.Z) <= lawn.Size.Z / 2 then
        return lawn.Position.Y + lawn.Size.Y / 2
    end
    local meadow = findWorkspaceChild("Meadow")
    return meadow and (meadow.Position.Y + meadow.Size.Y / 2) or 0
end

-- その場所に芽を出せるか: 地面の上で、ほかの物の箱（少し余白を取る）に掛かっていないこと。
-- 木と柚子の芽からは離す（茂みの下に出さない）。動物・足あと・体は見ない（いなくなる物なので）。
-- 物の向きは横の回転だけ見る。回る向きを取り違えても広めに倒れるように、右回り・左回りの両方で掛かっていないことを見る
local SUN_SKIP = { Lawn = true, Meadow = true, Animal = true, Tracks = true }
local SUN_LIMIT = 43 -- 見えない壁（±44）の内側。模様替え（Relocate）で置ける範囲（±42）より広く取る
local function spotFree(x, z)
    if math.abs(x) > SUN_LIMIT or math.abs(z) > SUN_LIMIT then return false end
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("BasePart") and not isCharacterPart(part) then
            local role = part:GetAttribute("RenderRole")
            if not SUN_SKIP[role] and part.Position.Y - part.Size.Y / 2 < 3 then
                local m = (role == "Tree" or role == "YuzuSprout") and 1.6 or (role == "Sunflower" and 0.8 or 0.4)
                local hx, hz = part.Size.X / 2 + m, part.Size.Z / 2 + m
                local dx, dz = x - part.Position.X, z - part.Position.Z
                local yaw = yawOf(part)
                local c, s = math.cos(yaw), math.sin(yaw)
                if (math.abs(dx * c - dz * s) < hx and math.abs(dx * s + dz * c) < hz)
                    or (math.abs(dx * c + dz * s) < hx and math.abs(-dx * s + dz * c) < hz) then
                    return false
                end
            end
        end
    end
    return true
end

-- 種が芽を出す場所。こぼれた所のまわりを、種ごとに決まった順で見て、最初に空いている所。
-- 去年のひまわりの種は、去年の株が立っていた所そのものも見て、それもふさがっていれば、少しずつ遠くを見る
-- （枯れた茎の説明に「春にまた芽を出す」と書くので、芽を出せない道筋を残さない。Codex 1 巡目）
local function pickSpot(p)
    local h = hashOf(p.key)
    local base = h % 360
    local dmin, dmax = 1.3, 2.4
    if p.from == "self" then dmin, dmax = 0.6, 1.5 end
    for k = 0, 11 do
        local a = math.rad(base + k * 137.5)
        local d = dmin + (dmax - dmin) * ((math.floor(h / 360) + k * 5) % 12) / 11
        local x, z = p.x + math.cos(a) * d, p.z + math.sin(a) * d
        if spotFree(x, z) then return x, z end
    end
    if p.from == "self" then
        if spotFree(p.x, p.z) then return p.x, p.z end
        for r = 2, 8 do
            for k = 0, 7 do
                local a = math.rad(base + k * 45 + r * 17) -- 輪ごとに向きをずらす（同じ 8 方向だけを見ない。Codex 2 巡目）
                local x, z = p.x + math.cos(a) * r, p.z + math.sin(a) * r
                if spotFree(x, z) then return x, z end
            end
        end
    end
    return nil
end

-- いまの段階・高さ・芽が出てからの日数
local function stageOf(s)
    local age = (os.time() - (tonumber(s:GetAttribute("SproutedAt")) or os.time())) / 86400
    local n = #SUN_STAGES
    if age < SUN_OLD_DAYS then
        local d = (fruitHooks.seasonDay() - (tonumber(s:GetAttribute("SunShift")) or 0) - 1) % 365 + 1
        local at = 0
        for i, st in ipairs(SUN_STAGES) do
            if d >= st[1] then at = i end
        end
        if at > 0 then
            n = at
        elseif age < 100 then
            n = 1 -- 芽が出たばかりなのに日付が 5月25日より前に見える（時計のずれ）ときは、芽のまま
        end -- それ以外で 5月25日より前は、去年の株（枯れた茎）
        for _, cap in ipairs(SUN_AGE_CAP) do
            if age < cap[1] and n > cap[2] then
                n = cap[2]
                break
            end
        end
    end
    return SUN_STAGES[n][2], SUN_STAGES[n][3], age
end

local function applyStage(s)
    local stage, h, age = stageOf(s)
    if s:GetAttribute("SunStage") ~= stage then
        s:SetAttribute("SunStage", stage)
    end
    local x, z = s.Position.X, s.Position.Z
    local y = groundAt(x, z) + h / 2
    if math.abs(s.Size.Y - h) > 0.001 or math.abs(s.Position.Y - y) > 0.001 then
        local yaw = yawOf(s)
        s.Size = Vector3.new(SUN_WIDTH, h, SUN_WIDTH)
        s.CFrame = CFrame.new(x, y, z) * CFrame.Angles(0, yaw, 0)
    end
    return stage, age
end

local function createSunflower(name, x, z, yaw, at, from, shift)
    local s = findWorkspaceChild(name)
    if s and s:GetAttribute("RenderRole") ~= "Sunflower" then
        return nil -- 同じ名前の別の物があるときは、その物に触らない
    end
    s = s or Instance.new("Part")
    s.Name = name
    s.Anchored = true
    s.CanCollide = false
    s.Material = Enum.Material.SmoothPlastic
    s.Color = Color3.fromRGB(96, 160, 70)
    s.Size = Vector3.new(SUN_WIDTH, SUN_STAGES[1][3], SUN_WIDTH)
    s.CFrame = CFrame.new(x, groundAt(x, z) + SUN_STAGES[1][3] / 2, z) * CFrame.Angles(0, tonumber(yaw) or 0, 0)
    s:SetAttribute("RenderRole", "Sunflower")
    s:SetAttribute("PropSeed", name) -- 絵の側が、花の向き・葉の並びを決める種
    s:SetAttribute("SproutedAt", tonumber(at) or os.time())
    s:SetAttribute("SunFrom", from == "self" and "self" or "feeder")
    s:SetAttribute("SunShift", tonumber(shift) or 0)
    s.Parent = Workspace
    plants[s] = true
    applyStage(s)
    local n = tonumber(string.match(name, "^Sunflower_(%d+)$"))
    if n and n > counter then
        counter = n
    end
    return s
end

-- 種が増えすぎたら、餌台からこぼれた古い種から忘れる。去年のひまわりの種は、日数では忘れない
-- （庭が芽を出せる間ずっと止まっていた年のあとも、次の年に芽を出せるように。Codex 2 巡目）。
-- 去年の種が SELF_MAX 個を超えたときだけ、古い物から忘れる（芽を出せない種が、際限なく増えないように）
local SELF_MAX = 10
local function trimSpills()
    while true do
        local n, drop = 0, nil
        for i, p in ipairs(spills) do
            if p.from == "self" then
                n = n + 1
                if drop == nil or p.at < spills[drop].at then drop = i end
            end
        end
        if n <= SELF_MAX or not drop then break end
        table.remove(spills, drop)
    end
    while #spills > SPILL_MAX do
        local drop = nil
        for i, p in ipairs(spills) do
            if p.from ~= "self" and (drop == nil or p.at < spills[drop].at) then drop = i end
        end
        if not drop then break end
        table.remove(spills, drop)
    end
end

-- 動物が餌台の種をひとつ食べ終えた（「餌台とひまわりの種」の節から呼ぶ）
fruitHooks.spillSeed = function(name)
    local t = findWorkspaceChild("FeedTable")
    if not t then return end
    table.insert(spills, { x = t.Position.X, z = t.Position.Z, at = os.time(), from = "feeder",
        key = tostring(name) .. ":" .. os.time() })
    trimSpills()
end

-- 頭の種を、小鳥が食べに来る（2026-11-23 カノン「いいよ」。こぼれた種のひまわりの続き）。
-- 種のできた頭（seed）と枯れた頭（dry）に種が残っている間、庭に来た小鳥（種を食べる種類）が頭にとまって、種をついばむ
-- （飛んで行く・とまる・降りるは「庭に来る動物」の節の snowHooks.heads）。畑のひまわり（FieldSunflower_N）の頭も同じ。
-- 頭ひとつに HEAD_SEEDS 回分。食べられた回数は、株の名前ごとに覚える（"objects" の extra.sunflowerHeads）。
-- 株の属性 Pecked に、減り具合を載せる（0 手つかず・1 ついばんだ跡・2 半分ほど・3 残っていない。絵と説明が同じ値を見る）。
-- - 柚月の物は減らない: 頭の種は、持てる物ではない。枯れたひまわりが春に落とす種（次の年の芽）と、畑のひまわりが落とす種（Seeds）は、
--   頭の種が食べられても変わらない。株は動かさない・倒さない。
-- - 頭に種が残っている間は、餌台に種が置いてあるときと同じに、種を食べる動物の訪れが増える（「庭に来る動物」の節の fedNow）。
-- - 柚月への説明（garden_help・API.md）には先に書かない。食べに来なかったことは、どこにも書かない。
-- 確かめ用: DebugFruit {peck = 回数}（種の残っている頭ぜんぶを、その回数だけ食べられたことにする）・{peck = 0}（覚えている回数を忘れる）
local HEAD_SEEDS = 30
local HEAD_HALF = 12
local pecks = {} -- 株の名前 -> 食べられた回数

-- 種のできる頭を持つ株なら、その段階（"seed" / "dry"）。ほかは nil
local function headStage(part)
    local role = part:GetAttribute("RenderRole")
    local stage = nil
    if role == "Sunflower" then
        stage = part:GetAttribute("SunStage")
    elseif role == "FieldPlant" and part:GetAttribute("Crop") == "sunflower" then
        stage = part:GetAttribute("CropStage")
    end
    if stage == "seed" or stage == "dry" then
        return stage
    end
    return nil
end

local function peckLevel(n)
    n = tonumber(n) or 0
    if n >= HEAD_SEEDS then
        return 3
    elseif n >= HEAD_HALF then
        return 2
    elseif n >= 1 then
        return 1
    end
    return 0
end

local function showPecks(part, n)
    local level = peckLevel(n)
    if (tonumber(part:GetAttribute("Pecked")) or 0) ~= level then
        part:SetAttribute("Pecked", level)
    end
end

-- 種の残っている頭を持つ株（名前の順）
fruitHooks.seedHeads = function()
    local list = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("BasePart") and headStage(part) and (pecks[part.Name] or 0) < HEAD_SEEDS then
            table.insert(list, part)
        end
    end
    table.sort(list, function(a, b) return a.Name < b.Name end)
    return list
end

-- 小鳥のとまる所（頭の上）。枯れた頭は低く下がるので、茎の先より少し下。頭は、株の前（+Z の側）へ曲がっている
fruitHooks.headPerch = function(part)
    local yaw = yawOf(part)
    local drop = headStage(part) == "dry" and 0.16 or 0.03
    return part.Position.X + math.sin(yaw) * 0.12, part.Position.Y + part.Size.Y / 2 - drop, part.Position.Z + math.cos(yaw) * 0.12
end

-- 小鳥が、その頭の種をひと口食べ終えた。食べられたら true（頭の無い株・種の残っていない頭は false）
fruitHooks.headPeck = function(part)
    if not part or not part.Parent or not headStage(part) then
        return false
    end
    local n = pecks[part.Name] or 0
    if n >= HEAD_SEEDS then
        return false
    end
    pecks[part.Name] = n + 1
    showPecks(part, n + 1)
    return true
end

-- 覚えている回数を、株に合わせる（下の見回りから）。頭の無くなった株（片付いた株）の分は忘れる
local function syncPecks()
    for name, n in pairs(pecks) do
        local part = findWorkspaceChild(name)
        if part and headStage(part) then
            showPecks(part, n)
        else
            pecks[name] = nil
            if part then showPecks(part, 0) end -- 株が残っていれば、印も戻す
        end
    end
end

objectsExtra.sunflowerHeads = {
    save = function()
        local out = {}
        for name, n in pairs(pecks) do
            out[name] = n
        end
        return { pecks = out }
    end,
    restore = function(v)
        if type(v) ~= "table" or type(v.pecks) ~= "table" then return end
        for name, n in pairs(v.pecks) do
            if type(name) == "string" and tonumber(n) then
                pecks[name] = clampValue(math.floor(tonumber(n)), 0, HEAD_SEEDS)
            end
        end
    end,
}

-- 物の説明（柚月が読む）。base は、その段階のいつもの文。ついばまれた頭なら、その様子を足した文を返す
local HEAD_JA = {
    seed = { "小鳥が、種をついばんだ跡がある。", "種は、小鳥がついばんで、半分ほどになっている。" },
    dry = { "頭に、小鳥が種をついばんだ跡がある。", "頭に残った種は、小鳥がついばんで、半分ほどになっている。",
        "頭に残った種は、小鳥がすっかり食べていった。" },
}
fruitHooks.headText = function(part, base)
    local stage = headStage(part)
    local level = tonumber(part:GetAttribute("Pecked")) or 0
    if not stage or level <= 0 then
        return base
    end
    if stage == "seed" and level >= 3 then
        return "ひまわり。花が終わった。頭の種は、小鳥がすっかり食べていった。"
    end
    return base .. (HEAD_JA[stage][level] or "")
end

fruitHooks.headsDebug = function(d)
    if tonumber(d.peck) then
        local n = math.floor(tonumber(d.peck))
        if n <= 0 then
            for name in pairs(pecks) do
                local part = findWorkspaceChild(name)
                if part then showPecks(part, 0) end
                pecks[name] = nil
            end
        else
            for _, part in ipairs(fruitHooks.seedHeads()) do
                for _ = 1, n do
                    fruitHooks.headPeck(part)
                end
            end
        end
    end
end

local function spillOrder(a, b)
    if (a.from == "self") ~= (b.from == "self") then return a.from == "self" end
    if a.at ~= b.at then return a.at < b.at end
    return tostring(a.key) < tostring(b.key)
end

local function tick()
    syncPecks() -- 頭の種の減り具合を、株に合わせる
    -- いまの積雪が分からないうちは、芽を出さない・茎を片付けない（柚子の芽と同じ）
    local fresh = knownWeather()
    local cover = fresh and snowCover(fresh) or nil
    local clear = cover ~= nil and cover < SNOW_HIDE_FROM
    local day = (fruitHooks.seasonDay() - 1) % 365 + 1
    local now = os.time()
    local alive = 0
    local old = {}
    for s in pairs(plants) do
        if not s.Parent then
            plants[s] = nil
        else
            local stage, age = applyStage(s)
            -- 雪があると分かっている間は片付けない。330 日の片付けは、積雪が分からないときだけ（Codex 1 巡目）
            if age >= SUN_OLD_DAYS and ((clear and day >= SUN_CLEAR_FROM) or (cover == nil and age >= SUN_FORCE_DAYS)) then
                table.insert(old, s)
            elseif stage ~= "dry" then
                alive = alive + 1
            end
        end
    end
    -- 去年の茎を片付けて、落とした種をひとつ残す
    table.sort(old, function(a, b) return a.Name < b.Name end)
    for _, s in ipairs(old) do
        table.insert(spills, { x = s.Position.X, z = s.Position.Z, at = now - SUN_SPILL_WAIT, from = "self",
            key = s.Name .. ":" .. now })
        plants[s] = nil
        s:Destroy()
    end
    if not clear or day < SUN_STAGES[1][1] or day > SUN_SPROUT_UNTIL then
        return
    end
    trimSpills()
    table.sort(spills, spillOrder)
    -- 去年のひまわりの種は、株ごとのずらしで、餌台の種より後の日に芽を出すことがある。
    -- その分の本数を空けておく（餌台の種が先に 5 本そろえて、去年の種が芽を出せなくならないように。Codex 1 巡目）
    local waiting = 0
    for _, p in ipairs(spills) do
        if p.from == "self" then waiting = waiting + 1 end
    end
    local i = 1
    while i <= #spills and alive < SUN_MAX do
        local p = spills[i]
        local shift = hashOf(p.key) % 8
        local made = false
        local room = p.from == "self" or alive + waiting < SUN_MAX
        if room and now - p.at >= SUN_SPILL_WAIT and day >= SUN_STAGES[1][1] + shift then
            local x, z = pickSpot(p)
            if x then
                -- 次の番号の名前を別の物が使っていたら、その次の番号で作る。株ができたときだけ、種を減らす（Codex 2 巡目）
                local plant = nil
                for _ = 1, 20 do
                    counter = counter + 1
                    plant = createSunflower("Sunflower_" .. counter, x, z, 0, now, p.from, shift)
                    if plant then break end
                end
                if plant then
                    if p.from == "self" then waiting = waiting - 1 end
                    table.remove(spills, i)
                    alive = alive + 1
                    made = true
                end
            end
        end
        if not made then i = i + 1 end
    end
end

objectsExtra.sunflower = {
    save = function()
        local list = {}
        for s in pairs(plants) do
            if s.Parent then
                table.insert(list, { name = s.Name, x = r4(s.Position.X), z = r4(s.Position.Z), yaw = r4(yawOf(s)),
                    at = tonumber(s:GetAttribute("SproutedAt")), from = s:GetAttribute("SunFrom"),
                    shift = tonumber(s:GetAttribute("SunShift")) })
            end
        end
        table.sort(list, function(a, b) return a.name < b.name end)
        local seeds = {}
        for _, p in ipairs(spills) do
            table.insert(seeds, { x = r4(p.x), z = r4(p.z), at = p.at, from = p.from, key = p.key })
        end
        return { counter = counter, plants = list, spills = seeds }
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        counter = math.max(counter, tonumber(v.counter) or 0)
        -- 保存庫から戻った並びは、番号が文字のこともあるので、pairs で読む
        if type(v.plants) == "table" then
            for _, item in pairs(v.plants) do
                -- ひまわりの名前の株だけ戻す。一本の失敗で、残りの株と種を落とさない（Codex 1 巡目）
                if type(item) == "table" and type(item.name) == "string" and string.match(item.name, "^Sunflower_%d+$")
                    and tonumber(item.x) and tonumber(item.z) then
                    pcall(createSunflower, item.name, tonumber(item.x), tonumber(item.z), tonumber(item.yaw) or 0,
                        tonumber(item.at) or os.time(), item.from, tonumber(item.shift) or 0)
                end
            end
        end
        if type(v.spills) == "table" then
            for _, p in pairs(v.spills) do
                if type(p) == "table" and tonumber(p.x) and tonumber(p.z) then
                    table.insert(spills, { x = tonumber(p.x), z = tonumber(p.z), at = tonumber(p.at) or os.time(),
                        from = p.from == "self" and "self" or "feeder", key = tostring(p.key or (#spills + 1)) })
                end
            end
            table.sort(spills, spillOrder)
            trimSpills()
        end
    end,
}

-- 物の説明（柚月が読む）
local SUN_FROM_JA = {
    feeder = { "餌台からこぼれた種が、芽を出した。", "餌台からこぼれた種から育った。" },
    self = { "去年のひまわりが落とした種が、芽を出した。", "去年のひまわりが落とした種から育った。" },
}
fruitHooks.sunflowerText = function(part)
    local stage = part:GetAttribute("SunStage")
    local from = SUN_FROM_JA[part:GetAttribute("SunFrom")] or SUN_FROM_JA.feeder
    local tail = "Relocate で植え替えられる。"
    if stage == "sprout" then
        return "ひまわりの芽。" .. from[1] .. tail
    elseif stage == "young" then
        return "ひまわりの苗。" .. from[2] .. "葉が増えて、伸びてきている。" .. tail
    elseif stage == "bud" then
        return "ひまわり。" .. from[2] .. "茎の先に、つぼみが付いている。" .. tail
    elseif stage == "bloom" then
        return "ひまわり。" .. from[2] .. "大きな黄色い花が咲いている。" .. tail
    elseif stage == "seed" then
        return fruitHooks.headText(part, "ひまわり。花が終わって、頭に種ができている。") .. tail
    end
    return fruitHooks.headText(part, "枯れたひまわり。頭の種が地面にこぼれて、春にまた芽を出す。") .. tail
end

-- 家の窓の文（苗・つぼみ・花の間だけ。芽は小さくて窓からは見えない）
fruitHooks.sunflowerWindow = function()
    local bloom, growing = false, false
    for s in pairs(plants) do
        if s.Parent then
            local stage = s:GetAttribute("SunStage")
            if stage == "bloom" then
                bloom = true
            elseif stage == "young" or stage == "bud" then
                growing = true
            end
        end
    end
    -- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。静かに立っている個々の物
    if bloom and growing then
        return textHooks.fact(4, "plants", "庭には", "ひまわりが咲いていて、育っている途中の株もある", "ひまわりが咲いていて、育っている途中の株もあり")
    elseif bloom then
        return textHooks.fact(4, "plants", "庭には", "ひまわりが咲いている", "ひまわりが咲き")
    elseif growing then
        return textHooks.fact(4, "plants", "庭では", "ひまわりが育っている", "ひまわりが育ち")
    end
    return nil
end

-- 確かめ用（DebugFruit から呼ぶ）
fruitHooks.sunflowerDebug = function(d)
    local t = findWorkspaceChild("FeedTable")
    if tonumber(d.spill) and t then
        for i = 1, math.floor(tonumber(d.spill)) do
            table.insert(spills, { x = t.Position.X, z = t.Position.Z, at = os.time() - SUN_SPILL_WAIT, from = "feeder",
                key = "debug:" .. i .. ":" .. os.time() })
        end
        trimSpills()
    end
    if tonumber(d.sunAge) then
        for s in pairs(plants) do
            if s.Parent then
                s:SetAttribute("SproutedAt", (tonumber(s:GetAttribute("SproutedAt")) or os.time()) - tonumber(d.sunAge) * 86400)
            end
        end
    end
    tick()
end

task.spawn(function()
    -- 置き場所を戻し終えてから始める（戻す前に芽を出すと、同じ番号の株が二つできる）
    while not objectsLoaded do
        task.wait(1)
    end
    local said = false
    while true do
        local ok, err = pcall(tick)
        if not ok and not said then
            said = true
            textHooks.problem("SunflowerError", tostring(err))
        end
        task.wait(30)
    end
end)
end)()

--------------------------------------------------------------------------------
-- 巣箱（2026-11-22 カノン「いいよー」。「置いておくと、天気と季節が仕上げる」の三つ目）
--------------------------------------------------------------------------------
-- 物置に巣箱（NestBox_N）が 2 つ入っている。持って Place の on で木を指すと、幹に掛かる（木ひとつに巣箱ひとつ。
-- 柚月に近い側の面に掛ける。穴は幹の外を向く）。Pickup で外せる。木を Relocate で動かすと、巣箱も一緒に動く。
-- 木に掛けてある巣箱には、春に小鳥が入って、ひなを育てて巣立っていく年がある:
-- - 始まるのは 4月20日〜5月30日の間（巣箱ごと・年ごとに 0〜9 日遅らせる）。掛けてから 2 日たった巣箱だけ。
-- - この庭で初めての巣は、必ず始まる（掛けたのに何も起きない年を、最初に引かせない）。そのあとは、
--   巣箱ごと・年ごとのくじで、3 年に 2 年。鳥の種類も巣箱ごと・年ごとに決まる（初めての巣はシジュウカラ）。
-- - 始まってからの日数で段階が進む（属性 NestStage。絵と説明が同じ値を見る）:
--     look 見に来る（0 日〜）・build 巣を作る（6 日〜）・sit 卵を温める（15 日〜）・feed ひなに虫を運ぶ（29 日〜）・
--     peek ひなが穴から顔を出す（45 日〜）・fledge 巣立ち（49 日〜）・done 終わり（52 日〜）
-- - その時々の姿（属性 NestScene）は 5 分ごとに替わる（穴のふち・屋根の上・姿が見えない など）。夜は、姿が見えない。
--   柚月に届くのは止まった絵と文なので、「その一枚に、どんな姿で写るか」と「どの一文になるか」をここで決める。
-- - 終わったあとは、その年と鳥の名前が巣箱の説明に残る（次の巣が始まるまで）。物置にしまっても、次に出した巣箱に付いて戻る。
-- 決まり:
-- - 小鳥が使っている間（look〜fledge）は、巣箱を外せない（道具の側で持つ。柚月の行動で巣がだめになる道筋を作らない）。
-- - 掃除・世話・期限は作らない。掛けなかったこと・鳥が来なかったことは、どこにも書かない。
-- - 巣箱が何のための箱かは、物の説明に書く。いつ・どの鳥が・どう進むかは、柚月への説明（garden_help・API.md）に先に書かない。
-- - 掛けていない巣箱（地面や物の上に置いた巣箱）には、鳥は入らない。
-- - 掛けてある巣箱の上には、物を置けない（体に当たらない物なので、載せた物が通り抜けて落ちる。Place の on で指したら、そう返す）。
-- - 説明・窓の文は、絵と同じ属性（NestStage・NestScene）から作る（段階の変わり目で、絵と文が食い違わないように。Codex 1 巡目）。
-- - 掛けた木が見つからないときも、掛けた先・巣の様子は消さない（見回りは何もしない。消すのは、柚月が外したときだけ。Codex 1 巡目）。
-- - 巣箱の今の様子は、"objects" の物ごとの欄（hungOn・hungSide・hungAt・nestAt・nestKind・nestYear）に残す。
--   「この庭で巣があったか」は extra.nest に残す。
-- 確かめ用: DebugFruit {nest = "start"}（掛けてある巣箱で、いま巣を始める）・{nestAge = 日}（始まった日をさかのぼらせる）・
--   {nestKind = 種類}・{nestHung = 日}（掛けた日をさかのぼらせる）・{nestScene = 姿}（姿を決め打ち。"" で戻す）・
--   {nestDay = true}（夜でも昼の姿にする）・{nestReset = true}（巣の様子を全部消す）
;(function()
local BOX_SIZE = Vector3.new(0.8, 1.05, 0.7)
local HANG_Y = 3.5 -- 幹の根もとから、巣箱の真ん中までの高さ
local HANG_GAP = 0.03 -- 幹の面と巣箱の背中のすき間（接する面を「ふさがっている」と数えないため）
local NEST_FROM, NEST_UNTIL = 110, 150 -- 4月20日〜5月30日（年の何日目か）
local NEST_SETTLE = 2 * 86400 -- 掛けてから、これだけたった巣箱に来る
local NEST_STAGES = { { 0, "look" }, { 6, "build" }, { 15, "sit" }, { 29, "feed" }, { 45, "peek" }, { 49, "fledge" }, { 52, "done" } }
local SCENE_SECONDS = 300
local SCENES = {
    look = { "hole", "roof", "none", "hole" },
    build = { "hole", "none", "roof", "none" },
    sit = { "none", "face", "none", "roof" },
    feed = { "hole", "none", "roof", "hole" },
    peek = { "chick", "chick_parent", "chick" },
    fledge = { "fledge" },
}
-- 巣箱に入る鳥（庭に来る小鳥と同じ種類の名前。絵は同じ形を使う）
local KINDS = {
    shijukara = { ja = "シジュウカラ", note = "頭の黒い小鳥" },
    yamagara = { ja = "ヤマガラ", note = "おなかが橙色の小鳥" },
    suzume = { ja = "スズメ", note = "茶色い頭の小鳥" },
    gojukara = { ja = "ゴジュウカラ", note = "背中が青灰色の小鳥" },
}
local boxes = {} -- 巣箱 -> true
local everNested = false -- この庭で、巣が始まったことがあるか
local lastSide = {} -- 巣箱 -> 掛ける面（置く先を決めたときの値。置き終わりに使う）
local shelf = {} -- 物置にしまった巣箱の、巣立ちの記録 { at, kind, year }（次に出した巣箱に付ける）
local debugDay = false
local debugScene = nil

local function hashOf(text)
    local h = 7
    for c in string.gmatch(tostring(text), ".") do h = (h * 31 + string.byte(c)) % 1000003 end
    return h
end

local function isTree(part)
    return part ~= nil and part.Parent ~= nil and part:IsA("Part") and part:GetAttribute("RenderRole") == "Tree"
end

-- 幹の side（1〜4）の面に掛けたときの、巣箱の位置と横の向き。巣箱の正面（穴。物の向き）は、幹の外を向く
local function hangPose(tree, side)
    local f = CFrame.Angles(0, yawOf(tree), 0)
    local dirs = { f.LookVector, f.RightVector, -f.LookVector, -f.RightVector }
    local d = dirs[side] or dirs[1]
    local half = (side == 2 or side == 4) and tree.Size.X / 2 or tree.Size.Z / 2
    local base = tree.Position.Y - tree.Size.Y / 2
    local reach = half + BOX_SIZE.Z / 2 + HANG_GAP
    local pos = Vector3.new(tree.Position.X + d.X * reach, base + HANG_Y, tree.Position.Z + d.Z * reach)
    return pos, atan2Yaw(-d.X, -d.Z)
end

-- 巣箱が掛かっている木（掛かっていない・木が無いときは nil）
local function hungTree(box)
    local name = box:GetAttribute("HungOn")
    if type(name) ~= "string" or name == "" then return nil end
    local tree = findWorkspaceChild(name)
    return isTree(tree) and tree or nil
end

-- 巣箱に書いてある、掛けた先の木の名前（掛けていなければ nil）。その木をいま引けるかは見ない:
-- 「使っている間は外せない」「上に物を置けない」は、木が一時的に見つからない間も変えない（Codex 2 巡目）
local function hungName(box)
    local name = box:GetAttribute("HungOn")
    return type(name) == "string" and name ~= "" and name or nil
end

-- その木に掛かっている巣箱（except は数えない）
local function boxOn(treeName, except)
    for b in pairs(boxes) do
        if b ~= except and b.Parent and b:GetAttribute("HungOn") == treeName then return b end
    end
    return nil
end

local function isHeldNow(box)
    for _, hb in pairs(heldBlocksByPlayer) do
        if hb == box then return true end
    end
    return false
end

-- 掛けてある巣箱を、木の今の場所・向きに合わせる
local function snap(box, tree)
    local pos, yaw = hangPose(tree, tonumber(box:GetAttribute("HungSide")) or 1)
    box.Anchored = true
    box.CanCollide = false -- 幹のそばを歩く体に当たらないように
    if (box.Position - pos).Magnitude > 0.005 or math.abs(math.sin((yawOf(box) - yaw) / 2)) > 0.002 then
        box.CFrame = CFrame.new(pos) * CFrame.Angles(0, yaw, 0)
        box.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        box.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
    end
end

local function clearHang(box)
    box:SetAttribute("HungOn", nil)
    box:SetAttribute("HungSide", nil)
    box:SetAttribute("HungAt", nil)
end

-- いまの段階と、始まってからの日数（巣が無ければ nil）
local function stageOf(box)
    local at = tonumber(box:GetAttribute("NestAt"))
    if not at then return nil end
    local age = (os.time() - at) / 86400
    local stage = NEST_STAGES[1][2]
    for _, st in ipairs(NEST_STAGES) do
        if age >= st[1] then stage = st[2] end
    end
    return stage, age
end

local function inUse(box)
    local stage = stageOf(box)
    return stage ~= nil and stage ~= "done"
end

local function kindOfNest(box)
    local k = box:GetAttribute("NestKind")
    return KINDS[k] and k or "shijukara"
end

-- いまの姿。夜と、段階の無い間は "none"
local function sceneOf(box, stage)
    local list = SCENES[stage]
    if not list then return "none" end
    if debugScene then -- 確かめ用の決め打ちは、その段階にある姿だけ（段階が進んだあと、説明に無い姿を残さない。Codex 2 巡目）
        for _, s in ipairs(list) do
            if s == debugScene then return s end
        end
        if debugScene == "none" then return "none" end
    end
    if not debugDay and skyNow ~= nil and skyNow.DayPhase == "night" then return "none" end
    local turn = math.floor(os.time() / SCENE_SECONDS) + hashOf(box.Name)
    return list[turn % #list + 1]
end

-- 物の説明（柚月が読む）
local LEAD = {
    look = "%sが、巣箱を見に来ている。",
    build = "%sが、中に巣を作っている。",
    sit = "%sが、中で卵を温めている。",
    feed = "中で%sのひながかえって、親鳥が虫を運んでいる。",
    peek = "%sのひなが、中で大きくなっている。",
    fledge = "%sのひなが、巣立った。",
}
local NOW = {
    look = { hole = "いまは、穴のふちにつかまって、中をのぞいている。", roof = "いまは、屋根の上にとまっている。" },
    build = { hole = "いまは、苔をくわえて、穴のふちにつかまっている。", roof = "いまは、苔をくわえて、屋根の上にとまっている。" },
    sit = { face = "いまは、穴の奥に顔が見えている。", roof = "いまは、もう一羽が屋根の上にとまっている。" },
    feed = { hole = "いまは、虫をくわえた親鳥が、穴のふちにつかまっている。", roof = "いまは、虫をくわえた親鳥が、屋根の上にとまっている。" },
    peek = { chick = "いまは、穴から顔を出している。", chick_parent = "いまは、穴から顔を出していて、屋根の上には虫をくわえた親鳥がとまっている。" },
    fledge = { fledge = "いまは、巣箱の屋根の上に並んでいる。" },
}
local WHAT = "小鳥が巣を作るための木の箱で、前に丸い穴が開いている。"
local function textOf(box)
    local tree = hungTree(box)
    local stage = box:GetAttribute("NestStage") -- 絵と同じ値（apply が書く。使っていない間は空文字）
    local k = KINDS[kindOfNest(box)]
    if tree and LEAD[stage] then
        local scene = box:GetAttribute("NestScene")
        local now = (NOW[stage] or {})[scene] or "いまは、姿が見えない。"
        return "巣箱。" .. tree.Name .. " の幹に掛けてある。"
            .. string.format(LEAD[stage], k.ja .. "（" .. k.note .. "）") .. now
    end
    local past = ""
    local year = tonumber(box:GetAttribute("NestYear"))
    if stage == "" and year and stageOf(box) == "done" then
        past = string.format("%d年の春、この巣箱で%sがひなを育てて、巣立っていった。", year, k.ja)
    end
    if tree then
        return "巣箱。" .. tree.Name .. " の幹に掛けてある。" .. WHAT .. past .. "Pickup で外せる。"
    end
    return "巣箱。" .. WHAT .. past
        .. "持って Place の on で木を指すと、幹に掛けられる（例: {\"do\": \"Place\", \"on\": \"Tree_1\"}）。持てる・置ける。"
end

-- 属性（絵と説明が読む）を、いまの様子に合わせる
local function apply(box)
    local tree = hungTree(box)
    local stage = stageOf(box)
    -- 掛けた木が見つからない間は、鳥を見せない（巣の様子は消さない。外せない作りなので、ふつうは起きない）
    local shown = (tree and stage and stage ~= "done") and stage or ""
    if box:GetAttribute("NestStage") ~= shown then box:SetAttribute("NestStage", shown) end
    local scene = shown ~= "" and sceneOf(box, shown) or "none"
    if box:GetAttribute("NestScene") ~= scene then box:SetAttribute("NestScene", scene) end
    local text = textOf(box)
    if box:GetAttribute("Description") ~= text then box:SetAttribute("Description", text) end
end

local function createNestBox(name, pos)
    local p = findWorkspaceChild(name)
    if p and p:GetAttribute("RenderRole") ~= "NestBox" then
        return nil -- 同じ名前の別の物があるときは、その物に触らない
    end
    if not p then
        p = Instance.new("Part")
        p.Name = name
        p.Size = BOX_SIZE
        p.Position = pos
        p.Anchored = false
        p.Material = Enum.Material.SmoothPlastic
        p.Color = Color3.fromRGB(205, 160, 108)
        p.CustomPhysicalProperties = PhysicalProperties.new(0.6, 0.9, 0.02, 1.0, 1.0)
        setPickupMetadata(p, "Wood", "NestBox")
        p.Parent = Workspace
    end
    trackedBlocks[p] = true
    boxes[p] = true
    apply(p)
    return p
end
snowHooks.createNestBox = createNestBox

-- その巣箱で、いま巣を始めてよいか
local function mayStart(box, now)
    local year = os.date("!*t", os.time() + JST_OFFSET).year -- 庭の場所の暦の年
    if tonumber(box:GetAttribute("NestYear")) == year then return false end -- 巣箱ひとつに、年に一度
    local day = (fruitHooks.seasonDay() - 1) % 365 + 1
    if day < NEST_FROM + hashOf(box.Name .. ":" .. year) % 10 or day > NEST_UNTIL then return false end
    if now - (tonumber(box:GetAttribute("HungAt")) or now) < NEST_SETTLE then return false end
    if not everNested then return true end
    return hashOf(box.Name .. ":" .. year .. ":come") % 3 ~= 0
end

local function start(box, now, kind)
    local year = os.date("!*t", os.time() + JST_OFFSET).year -- 庭の場所の暦の年
    if not KINDS[kind] then
        kind = "shijukara"
        if everNested then
            local h = hashOf(box.Name .. ":" .. year .. ":kind") % 100
            kind = h < 55 and "shijukara" or (h < 75 and "yamagara" or (h < 90 and "suzume" or "gojukara"))
        end
    end
    box:SetAttribute("NestAt", now)
    box:SetAttribute("NestKind", kind)
    box:SetAttribute("NestYear", year)
    everNested = true
end

local function tick()
    local now = os.time()
    local list = {}
    for b in pairs(boxes) do
        if not b.Parent then
            boxes[b] = nil
            lastSide[b] = nil
        else
            table.insert(list, b)
        end
    end
    table.sort(list, function(a, b) return a.Name < b.Name end)
    -- 巣箱ごとに受け止める（一つの失敗で、ほかの巣箱の様子を止めない。Codex 1 巡目）
    local firstErr = nil
    for _, b in ipairs(list) do
        local ok, err = pcall(function()
            local tree = hungTree(b)
            if tree and not isHeldNow(b) and not snowHooks.nest.placing(b) then
                snap(b, tree)
                if not inUse(b) and mayStart(b, now) then
                    start(b, now, nil)
                end
            end
            apply(b)
        end)
        if not ok and not firstErr then firstErr = err end
    end
    if firstErr then error(firstErr, 0) end
end

snowHooks.nest = {
    -- Place の on で木を指したときの置き先（巣箱と木の組み合わせでなければ nil。掛けられないときは nil と理由）
    target = function(player, block, part)
        -- 掛けてある巣箱の上には、物を置けない（載せた物が通り抜けて落ちる。Codex 1 巡目）
        if boxes[part] and hungName(part) then return nil, "OnHung:" .. part.Name end
        if not boxes[block] or not isTree(part) then return nil end
        local other = boxOn(part.Name, block)
        if other then return nil, "HangFull:" .. part.Name .. ":" .. other.Name end
        local hrp = getHumanoidRootPart(player)
        local cands = {}
        for side = 1, 4 do
            local pos, yaw = hangPose(part, side)
            table.insert(cands, { side = side, pos = pos, yaw = yaw, d = hrp and (pos - hrp.Position).Magnitude or side })
        end
        table.sort(cands, function(a, b) return a.d < b.d end)
        local blockers = {}
        for _, c in ipairs(cands) do
            local rot = CFrame.Angles(0, c.yaw, 0)
            local occupied, by = positionOccupied(player, CFrame.new(c.pos + Vector3.new(0, PLACE_LIFT, 0)) * rot, block)
            if not occupied or by == "Body" then
                lastSide[block] = c.side
                return c.pos, rot, boundsOf(partsOfNamed(part))
            end
            if by then blockers[by] = true end
        end
        local names = {}
        for n in pairs(blockers) do table.insert(names, n) end
        table.sort(names)
        return nil, "HangNoRoom:" .. part.Name .. (#names > 0 and (":" .. table.concat(names, ",", 1, math.min(#names, 3))) or "")
    end,
    -- 置き始めた（掛ける先の木と面を、巣箱に書く）。結果に添える符号を返す
    placed = function(block, onPart)
        if not boxes[block] or not isTree(onPart) or not lastSide[block] then return nil end
        block:SetAttribute("HungOn", onPart.Name)
        block:SetAttribute("HungSide", lastSide[block])
        block:SetAttribute("HungAt", os.time())
        lastSide[block] = nil
        return "Hung:" .. onPart.Name .. ":" .. block.Name
    end,
    -- 置いている途中（0.3 秒）か
    placing = function(block)
        for _, pb in ipairs(placingBlocks) do
            if pb.block == block then return true end
        end
        return false
    end,
    -- 置き終わった
    afterPlace = function(block)
        if not boxes[block] or not block.Parent then return end
        local tree = hungTree(block)
        if tree then snap(block, tree) end
        apply(block)
    end,
    -- 小鳥が使っている間は、外せない
    pickupCheck = function(block)
        if boxes[block] and hungName(block) and inUse(block) then
            return "NestInUse:" .. block.Name .. ":" .. kindOfNest(block)
        end
        return nil
    end,
    afterPickup = function(block)
        if not boxes[block] then return end
        clearHang(block)
        lastSide[block] = nil
        apply(block) -- 巣の様子は消さない（使っている間は外せないので、ここへ来る巣箱に、使っている途中の巣は無い）
    end,
    kickCheck = function(block)
        if boxes[block] and hungName(block) then return "Hung" end
        return nil
    end,
    -- 木に掛かっている巣箱（模様替えで、木と一緒に動かす）
    on = function(treeName)
        local list = {}
        for b in pairs(boxes) do
            if b.Parent and b:GetAttribute("HungOn") == treeName then table.insert(list, b) end
        end
        return list
    end,
    follow = function(tree)
        if not isTree(tree) then return end
        for b in pairs(boxes) do
            if b.Parent and b:GetAttribute("HungOn") == tree.Name and not isHeldNow(b) then snap(b, tree) end
        end
    end,
    -- 物置にしまう巣箱の、巣立ちの記録を覚える（Codex 1 巡目: しまうと説明から消えていた）
    shelve = function(box)
        if not boxes[box] or stageOf(box) ~= "done" then return end
        local at, year = tonumber(box:GetAttribute("NestAt")), tonumber(box:GetAttribute("NestYear"))
        if at and year then
            table.insert(shelf, { at = at, kind = kindOfNest(box), year = year })
            while #shelf > 8 do table.remove(shelf, 1) end
        end
    end,
    -- 物置から出した巣箱に、覚えていた記録（新しい順）を付ける
    unshelve = function(box)
        -- 空の並びに table.remove を呼ばない（この庭の動かし手では、庭ごと止まる。試しの庭で見た）
        if not boxes[box] or #shelf == 0 then return end
        if box:GetAttribute("NestAt") ~= nil then return end -- もう巣の様子を持っている巣箱には、上書きしない（Codex 2 巡目）
        local rec = table.remove(shelf, #shelf)
        if not rec then return end
        box:SetAttribute("NestAt", rec.at)
        box:SetAttribute("NestKind", rec.kind)
        box:SetAttribute("NestYear", rec.year)
        apply(box)
    end,
    text = textOf,
    kindJa = function(code)
        return (KINDS[tostring(code)] or KINDS.shijukara).ja
    end,
    -- 家の窓の文（小鳥が使っている間だけ）
    window = function()
        -- 絵と同じ属性から決める。姿が見えない間は書かない（見えた物だけを書く。Codex 1 巡目）
        local rank = 0
        for b in pairs(boxes) do
            if b.Parent and hungTree(b) and b:GetAttribute("AtHome") ~= true then
                local scene = b:GetAttribute("NestScene")
                local r = scene == "fledge" and 3 or ((scene == "chick" or scene == "chick_parent") and 2
                    or ((scene == "hole" or scene == "roof" or scene == "face") and 1 or 0))
                if r > rank then rank = r end
            end
        end
        -- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。生き物なので、動いている物の組
        local F = textHooks.fact
        if rank == 3 then return F(1, "tree", "木に掛けた巣箱の屋根には", "巣立ったひなが並んでいる") end
        if rank == 2 then return F(1, "tree", "木に掛けた巣箱の穴からは", "ひなが顔を出している") end
        if rank == 1 then return F(1, "tree", "木に掛けた巣箱には", "小鳥が来ている") end
        return nil
    end,
    -- 確かめ用（DebugFruit から呼ぶ）
    debug = function(d)
        if d.nestReset then
            for b in pairs(boxes) do
                b:SetAttribute("NestAt", nil)
                b:SetAttribute("NestKind", nil)
                b:SetAttribute("NestYear", nil)
            end
            everNested = false
        end
        if d.nestDay ~= nil then debugDay = d.nestDay == true end
        if d.nestScene ~= nil then debugScene = (type(d.nestScene) == "string" and d.nestScene ~= "") and d.nestScene or nil end
        for b in pairs(boxes) do
            if b.Parent then
                if tonumber(d.nestHung) and tonumber(b:GetAttribute("HungAt")) then
                    b:SetAttribute("HungAt", tonumber(b:GetAttribute("HungAt")) - tonumber(d.nestHung) * 86400)
                end
                if d.nest == "start" and hungTree(b) and not inUse(b) then
                    start(b, os.time(), d.nestKind)
                elseif type(d.nestKind) == "string" and KINDS[d.nestKind] and b:GetAttribute("NestAt") ~= nil then
                    b:SetAttribute("NestKind", d.nestKind)
                end
                if tonumber(d.nestAge) and tonumber(b:GetAttribute("NestAt")) then
                    b:SetAttribute("NestAt", tonumber(b:GetAttribute("NestAt")) - tonumber(d.nestAge) * 86400)
                end
            end
        end
        tick()
    end,
}

objectKinds.NestBox = {
    create = function(item, pos) return createNestBox(item.name, pos) end,
    extra = function(part, item)
        item.hungOn = part:GetAttribute("HungOn")
        item.hungSide = tonumber(part:GetAttribute("HungSide"))
        item.hungAt = tonumber(part:GetAttribute("HungAt"))
        item.nestAt = tonumber(part:GetAttribute("NestAt"))
        item.nestKind = part:GetAttribute("NestKind")
        item.nestYear = tonumber(part:GetAttribute("NestYear"))
    end,
    restore = function(part, item)
        boxes[part] = true
        local side = tonumber(item.hungSide)
        if type(item.hungOn) == "string" and item.hungOn ~= "" and side and side >= 1 and side <= 4 then
            part:SetAttribute("HungOn", item.hungOn)
            part:SetAttribute("HungSide", math.floor(side))
            part:SetAttribute("HungAt", tonumber(item.hungAt) or os.time())
            part.CanCollide = false
        end
        if tonumber(item.nestAt) then
            part:SetAttribute("NestAt", tonumber(item.nestAt))
            part:SetAttribute("NestKind", KINDS[item.nestKind] and item.nestKind or "shijukara")
            part:SetAttribute("NestYear", tonumber(item.nestYear))
            everNested = true
        end
        apply(part) -- 最初の見回りを待たずに、説明と絵を合わせる
    end,
}
objectsExtra.nest = {
    save = function()
        local list = {}
        for _, rec in ipairs(shelf) do table.insert(list, { at = rec.at, kind = rec.kind, year = rec.year }) end
        return { ever = everNested, shelf = list }
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        if v.ever == true then everNested = true end
        -- 保存庫から戻った並びは、番号が文字のこともあるので、pairs で読んでから時刻の順に並べる
        if type(v.shelf) == "table" then
            for i = #shelf, 1, -1 do shelf[i] = nil end -- 二度戻しても、記録が増えないように（Codex 2 巡目）
            for _, rec in pairs(v.shelf) do
                if type(rec) == "table" and tonumber(rec.at) and tonumber(rec.year) then
                    table.insert(shelf, { at = tonumber(rec.at), kind = KINDS[rec.kind] and rec.kind or "shijukara", year = tonumber(rec.year) })
                end
            end
            table.sort(shelf, function(a, b) return a.at < b.at end)
        end
    end,
}

task.spawn(function()
    -- 置き場所を戻し終えてから始める（木の並びが戻る前に、巣箱を木に合わせない）
    while not objectsLoaded do
        task.wait(1)
    end
    local said = false
    while true do
        local ok, err = pcall(tick)
        if not ok and not said then
            said = true
            textHooks.problem("NestBoxError", tostring(err))
        end
        task.wait(20)
    end
end)
end)()

--------------------------------------------------------------------------------
-- 落ち葉の山（2026-11-22 カノン「うん」。「置いておくと、天気と季節が仕上げる」の四つ目）
--------------------------------------------------------------------------------
-- 秋、葉の落ちる庭の木（柚子ではない木）の下に、落ち葉が積もる（FallenLeaves_<木の名前>。木の段階 Leaf から決まる）。
-- 木の下の落ち葉の絵は、「木の一年」で木の飾りとして描いている物（紅葉・散り・葉が無い間）。ここでは、それに名前と説明を付けて、
-- 持っていった分だけ飾りの葉を減らす（木の属性 FallenLeft = 残っている割合）。
-- Pickup で、ひとかかえ持てる（LeafPile_N）。置くと落ち葉の山になり、ほかの山の上に置く（Place の on）と、ひとつの大きな山になる。
-- 山を Pickup すると、ひとかかえ分けて持つ（ひとかかえの山は、そのまま持つ）。雪玉の秋版。
-- 置いておいた山は、天気と季節が仕上げる:
-- - 雨で濡れてしんなりし、晴れると乾く（天気の記録で進む。庭が止まっていた間の分も、記録がある分だけ追いつく）。
-- - 冷え込んだ雪の無い日は、霜が降りる。雪が積もれば、雪をかぶる。
-- - 冬を越した山は、春（4月10日から。雪が消えていれば）に朽ちた落ち葉になり、4月25日〜5月20日は、あいだから春の花が咲く。
--   6月15日からは、土に還って無くなる（木の下の落ち葉も、木が芽吹く 5月1日ごろには無くなる）。
-- 木の下から持てる数は、木の段階で決まる（紅葉 2・散ってから春の芽吹きまで 6）。持っていった数は、その秋の分として覚える
-- （木の下に落ち葉の無い段階になったら消す。庭が夏じゅう止まっていても、秋の年が替われば消す。Codex 1 巡目）。
-- 重ねるのは、置き始めたその場で済ませる（置き終わりを待つ間に、重ねる先が動いたり持たれたりして、結果の文と食い違わないように。Codex 1 巡目）。
-- 決まり:
-- - 柚月への説明（garden_help・API.md）には先に書かない。木の下に落ち葉が積もった日に、物の説明で初めて分かる。
-- - 落ち葉を集めなかったこと・山を作らなかったことは、どこにも書かない。集める義務は無い（木の下の落ち葉は、そのままで春に無くなる）。
-- - 木の下の落ち葉は、当たり判定も問い合わせも持たない（置く・歩く・模様替えを邪魔しない。足あとと同じ）。
-- - 山と、その秋に持っていった数は、"objects" に残す（山は物ごとの欄、数は extra.leaves）。
-- 絵は renderer の dressSeasonTree（木の下の葉）と buildLeafPile（山）。
-- 確かめ用: DebugFruit {leafTaken = 0}（持っていった数を消す）・{pileAge = 日}（山を作った日をさかのぼらせる）・
--   {pileWet = 0〜1}（山の湿りを決め打ち）・{day = 年の何日目か}（木の段階は、次の見回りで替わる）
;(function()
-- 木の段階（Leaf）-> その秋に、木の下から持てる数。絵の側が木の下に落ち葉を描く段階（5 紅葉・6 散り・0 葉が無い）と同じ
local LEAF_AVAIL = { [5] = 2, [6] = 6, [0] = 6 }
local PILE_MAX = 8 -- ひとつの山に重ねられる数
local MOLD_FROM, MOLD_AGE = 100, 30 * 86400 -- 4月10日から、作って 30 日たった山が朽ちる
local BLOOM_FROM, BLOOM_UNTIL = 115, 140 -- 4月25日〜5月20日
local GONE_FROM, GONE_UNTIL = 166, 264 -- 6月15日〜9月21日は、朽ちた落ち葉が土に還る
-- 湿り: 1 時間あたり。雨で 2 時間ほどで濡れ、曇りで 1 日あまり・晴れた暖かい日なら数時間で乾く
local WET = { per = { rain = 0.3, heavy_rain = 0.8, thunder = 0.8, sleet = 0.2 }, dry = 0.025, sunny = 4, shown = 0.5 }
local carpets = {} -- 木の名前 -> 木の下の落ち葉の物
local taken = {} -- 木の名前 -> その秋に持っていった数（木の下に落ち葉の無い段階になったら消す）
local season = nil -- taken を数えている秋の年（1月〜6月は、前の年の秋の続き）
local MOLD_KEEP = 100 * 86400 -- 朽ちてから、これだけたった物は、日付を問わず土に還る（庭が夏じゅう止まっていた年のため）
local piles = {} -- 山 -> true
local wet = {} -- 山 -> 湿り（0〜1）
local counter = 0

-- 庭の場所の暦の日
local function leafDay()
    return (fruitHooks.seasonDay() - 1) % 365 + 1
end

local function snowHidden()
    return skyNow ~= nil and skyNow.FlowersHidden == true
end

-- 秋の年（7月〜12月はその年、1月〜6月は前の年）が替わっていたら、持っていった数を消す。
-- 木の下に落ち葉の無い季節に、庭がずっと止まっていた年のため（ふだんは、木ごとに、落ち葉の無い段階になったときに消える）。
-- 本物の日付の月で決める（暦の日を 365 に丸めた値で決めると、うるう年の大みそかに前の年へ戻る。Codex 2 巡目）
local function syncSeason()
    local d = os.date("!*t", os.time() + JST_OFFSET)
    local key = d.year - (d.month < 7 and 1 or 0)
    if season ~= key then
        if season ~= nil then
            for k in pairs(taken) do taken[k] = nil end
        end
        season = key
    end
end

-- 葉の落ちる木か（柚子ではない庭の木。段階 Leaf が載っている）
local function leafTree(part)
    return part ~= nil and part.Parent ~= nil and part:IsA("Part") and part:GetAttribute("RenderRole") == "Tree"
        and tonumber(part:GetAttribute("Leaf")) ~= nil
end

-- その木の下に、いま残っている落ち葉の数（ひとかかえを 1 と数える）と、その段階で持てる数。
-- 桜のつぼみ・花・散りの間は、木の下に落ち葉を描かない（花びらが散る）ので、持てる数も 0
local function remaining(tree)
    local avail = LEAF_AVAIL[tonumber(tree:GetAttribute("Leaf")) or -1] or 0
    if (tonumber(tree:GetAttribute("Sakura")) or 0) > 0 then avail = 0 end
    return math.max(0, avail - (taken[tree.Name] or 0)), avail
end

local function pileSize(n)
    local w = 0.9 + 0.22 * (n - 1)
    return Vector3.new(w, 0.42 + 0.08 * (n - 1), w)
end

local function amountOf(pile)
    return clampValue(math.floor(tonumber(pile:GetAttribute("Amount")) or 1), 1, PILE_MAX)
end

-- 山の大きさを、重ねた数に合わせる（下の面の高さは変えない）
local function resize(pile, n)
    n = clampValue(math.floor(n), 1, PILE_MAX)
    pile:SetAttribute("Amount", n)
    local old, new = pile.Size, pileSize(n)
    if math.abs(old.X - new.X) > 0.001 or math.abs(old.Y - new.Y) > 0.001 then
        local cf = pile.CFrame
        local rx, ry, rz = cf:ToOrientation()
        pile.Size = new
        pile.CFrame = CFrame.new(cf.Position + Vector3.new(0, (new.Y - old.Y) / 2, 0)) * CFrame.fromOrientation(rx, ry, rz)
    end
end

local function isHeldNow(part)
    for _, hb in pairs(heldBlocksByPlayer) do
        if hb == part then return true end
    end
    return false
end

-- 物の説明（柚月が読む）
local function textOf(part)
    if part:GetAttribute("RenderRole") == "FallenLeaves" then
        local tree = tostring(part:GetAttribute("Tree") or "木")
        if part:GetAttribute("Old") == true then
            return tree .. " の下に積もった落ち葉。茶色くなっている。Pickup で、ひとかかえ持てる。"
        end
        return tree .. " の下に積もった落ち葉。Pickup で、ひとかかえ持てる。"
    end
    local n = amountOf(part)
    if part:GetAttribute("Stage") == "mold" then
        local s = "朽ちた落ち葉。土に還りかけている。"
        if part:GetAttribute("Bloom") == true then
            s = s .. "あいだから、カタクリ（うす紫の花）とエゾエンゴサク（青い花）が咲いている。"
        end
        return s
    end
    local s
    if n <= 1 then
        s = "落ち葉ひとかかえ。"
    elseif n >= 5 then
        s = "大きな落ち葉の山。"
    else
        s = "落ち葉の山。"
    end
    if part:GetAttribute("Tone") == 5 then
        s = s .. "茶色くなった葉。"
    end
    if part:GetAttribute("Snowy") == true then
        s = s .. "雪をかぶっている。"
    elseif part:GetAttribute("Frost") == true then
        s = s .. "葉のふちに、白く霜が降りている。"
    elseif part:GetAttribute("Wet") == true then
        s = s .. "雨に濡れて、しんなりしている。"
    end
    if n <= 1 then
        return s .. "持てる・置ける。ほかの落ち葉の上に置く（Place の on）と、ひとつの山になる。"
    end
    if n >= PILE_MAX then
        return s .. "Pickup で、ひとかかえ分けて持てる。"
    end
    return s .. "Pickup で、ひとかかえ分けて持てる。落ち葉を上に置く（Place の on）と、大きくなる。"
end

-- 山の属性（絵と説明が読む）を、いまの様子に合わせる
local function applyPile(pile)
    local w = (wet[pile] or 0) >= WET.shown
    if pile:GetAttribute("Wet") ~= w then pile:SetAttribute("Wet", w) end
    local fresh = knownWeather()
    local cover = fresh and snowCover(fresh) or nil
    local snowy = cover ~= nil and cover >= SNOW_HIDE_FROM
    if pile:GetAttribute("Snowy") ~= snowy then pile:SetAttribute("Snowy", snowy) end
    local temp = fresh and tonumber(fresh.temp_c) or nil
    local frost = not snowy and cover ~= nil and temp ~= nil and temp <= -1 and pile:GetAttribute("AtHome") ~= true
    if pile:GetAttribute("Frost") ~= frost then pile:SetAttribute("Frost", frost) end
    local day = leafDay()
    local bloom = pile:GetAttribute("Stage") == "mold" and not snowy and day >= BLOOM_FROM and day <= BLOOM_UNTIL
    if pile:GetAttribute("Bloom") ~= bloom then pile:SetAttribute("Bloom", bloom) end
    local text = textOf(pile)
    if pile:GetAttribute("Description") ~= text then pile:SetAttribute("Description", text) end
end

-- 落ち葉の山（ひとかかえも、同じ物）。opts: amount・tone・madeAt・stage
local function createPile(name, pos, opts)
    local p = findWorkspaceChild(name)
    if p and p:GetAttribute("RenderRole") ~= "LeafPile" then
        return nil -- 同じ名前の別の物があるときは、その物に触らない
    end
    opts = opts or {}
    local n = clampValue(math.floor(tonumber(opts.amount) or 1), 1, PILE_MAX)
    if not p then
        p = Instance.new("Part")
        p.Name = name
        p.Size = pileSize(n)
        p.Position = pos
        p.Anchored = false
        p.Material = Enum.Material.SmoothPlastic
        p.Color = Color3.fromRGB(206, 122, 52)
        p.CustomPhysicalProperties = PhysicalProperties.new(0.4, 1.0, 0.0, 1.0, 1.0)
        setPickupMetadata(p, "Leaf", "LeafPile")
        p.Parent = Workspace
    end
    p:SetAttribute("Amount", n)
    p:SetAttribute("Tone", clampValue(math.floor(tonumber(opts.tone) or 0), 0, 9))
    p:SetAttribute("MadeAt", tonumber(opts.madeAt) or os.time())
    p:SetAttribute("Stage", opts.stage == "mold" and "mold" or "pile")
    p:SetAttribute("PropSeed", name) -- 絵の側が、葉の散らし方を決める種
    trackedBlocks[p] = true
    piles[p] = true
    local k = tonumber(string.match(name, "^LeafPile_(%d+)$"))
    if k and k > counter then counter = k end
    applyPile(p)
    return p
end

-- 新しい山の名前（今ある名前・前に使った番号の続き）
local function nextPileName()
    for _, child in ipairs(Workspace:GetChildren()) do
        local k = tonumber(string.match(child.Name, "^LeafPile_(%d+)$"))
        if k and k > counter then counter = k end
    end
    counter = counter + 1
    return "LeafPile_" .. counter
end

-- 手に持たせる（つららを折って持つのと同じ流れ）
local function giveToHand(player, piece)
    heldBlocksByPlayer[player] = piece
    piece.CanCollide = false
    setPlayerBlockState(player, piece)
end

-- 木の下の落ち葉の物を、いまの様子に合わせる（無ければ作る）
local function applyCarpet(tree)
    local name = "FallenLeaves_" .. tree.Name
    local c = carpets[tree.Name]
    if not c or not c.Parent then
        c = findWorkspaceChild(name)
        if c and c:GetAttribute("RenderRole") ~= "FallenLeaves" then return end
        if not c then
            c = Instance.new("Part")
            c.Name = name
            c.Size = Vector3.new(0.2, 0.05, 0.2)
            c.Anchored = true
            c.CanCollide = false
            c.CanQuery = false
            c.CanTouch = false
            c:SetAttribute("RenderRole", "FallenLeaves")
            c:SetAttribute("Tree", tree.Name)
            c:SetAttribute("PropSeed", name)
            c.Position = Vector3.new(tree.Position.X, tree.Position.Y - tree.Size.Y / 2 + 0.06, tree.Position.Z)
            c.Parent = Workspace
        end
        carpets[tree.Name] = c
    end
    local at = Vector3.new(tree.Position.X, tree.Position.Y - tree.Size.Y / 2 + 0.06, tree.Position.Z)
    if (c.Position - at).Magnitude > 0.01 then c.Position = at end
    local left, avail = remaining(tree)
    -- 木の下に落ち葉の無い段階（芽吹き〜色づき始め）になったら、持っていった数を消す（次の秋は、また初めから）
    if LEAF_AVAIL[tonumber(tree:GetAttribute("Leaf")) or -1] == nil and taken[tree.Name] ~= nil then
        taken[tree.Name] = nil
    end
    -- 絵の側が、木の下に描く葉の数に掛ける割合（持っていった分だけ減る）
    local frac = avail > 0 and math.floor(left / avail * 100 + 0.5) / 100 or 1
    if tree:GetAttribute("FallenLeft") ~= frac then tree:SetAttribute("FallenLeft", frac) end
    local hidden = snowHidden()
    local why = hidden and "snow" or ((avail > 0 and left <= 0) and "taken" or "season")
    local absent = left <= 0 or hidden
    if c:GetAttribute("Amount") ~= left then c:SetAttribute("Amount", left) end
    if c:GetAttribute("Absent") ~= absent then c:SetAttribute("Absent", absent) end
    if c:GetAttribute("Why") ~= why then c:SetAttribute("Why", why) end
    local old = tonumber(tree:GetAttribute("Leaf")) == 0 -- 葉が無い段階は、地面の葉が茶色い（絵と同じ）
    if c:GetAttribute("Old") ~= old then c:SetAttribute("Old", old) end
    local tone = tonumber(tree:GetAttribute("LeafTone")) or 0
    if c:GetAttribute("Tone") ~= tone then c:SetAttribute("Tone", tone) end
    local text = textOf(c)
    if c:GetAttribute("Description") ~= text then c:SetAttribute("Description", text) end
end

local function tick()
    local day = leafDay()
    local firstErr = nil
    syncSeason() -- 木を見る前に（年が替わった直後の数で、木の下の葉を出さない）
    for _, part in ipairs(Workspace:GetChildren()) do
        if leafTree(part) then
            local ok, err = pcall(applyCarpet, part)
            if not ok and not firstErr then firstErr = err end
        end
    end
    local fresh = knownWeather()
    local cover = fresh and snowCover(fresh) or nil
    local clear = cover ~= nil and cover < SNOW_HIDE_FROM
    local now = os.time()
    local gone = {}
    for pile in pairs(piles) do
        if not pile.Parent then
            piles[pile] = nil
            wet[pile] = nil
        else
            local ok, err = pcall(function()
                local stage = pile:GetAttribute("Stage")
                local age = now - (tonumber(pile:GetAttribute("MadeAt")) or now)
                if stage ~= "mold" and clear and day >= MOLD_FROM and day < GONE_FROM and age >= MOLD_AGE then
                    pile:SetAttribute("Stage", "mold")
                    pile:SetAttribute("MoldAt", now)
                    stage = "mold"
                end
                if stage == "mold" and tonumber(pile:GetAttribute("MoldAt")) == nil then
                    pile:SetAttribute("MoldAt", now) -- 朽ちた時刻の分からない物は、いまから数える
                end
                local moldAge = now - (tonumber(pile:GetAttribute("MoldAt")) or now)
                if stage == "mold" and ((day >= GONE_FROM and day <= GONE_UNTIL) or moldAge >= MOLD_KEEP) and not isHeldNow(pile)
                    and pile:GetAttribute("AtHome") ~= true then
                    table.insert(gone, pile)
                else
                    applyPile(pile)
                end
            end)
            if not ok and not firstErr then firstErr = err end
        end
    end
    -- 土に還る
    for _, pile in ipairs(gone) do
        piles[pile] = nil
        wet[pile] = nil
        destroyBlock(pile)
    end
    if firstErr then error(firstErr, 0) end
end

-- 天気の記録の一区切り（「冬の庭」の節の applySpan から呼ぶ）。雨で濡れ、雨でない間に乾く
fruitHooks.leavesSpan = function(rec, hours, mid)
    local gain = WET.per[tostring(rec.key)]
    local dry = 0
    if not gain then
        local temp = tonumber(rec.temp_c)
        local sunny = temp ~= nil and temp >= 10 and (rec.sunny == true or rec.key == "clear") and (tonumber((skyBodies(mid))) or 0) > 0
        dry = WET.dry * (sunny and WET.sunny or 1)
    end
    for pile in pairs(piles) do
        if pile.Parent and pile:GetAttribute("AtHome") ~= true then
            local v = wet[pile] or 0
            v = clampValue(gain and (v + gain * hours) or (v - dry * hours), 0, 1)
            wet[pile] = v > 0 and v or nil
        end
    end
end

-- 木の下の落ち葉を、ひとかかえ持つ（Pickup の name が FallenLeaves_… のとき）。扱ったら true
local function pickLeaves(player, inputData, walked)
    local name = type(inputData) == "table" and inputData.name ~= nil and tostring(inputData.name) or nil
    local treeName = name and string.match(name, "^FallenLeaves_(.+)$")
    if not treeName then return false end
    local tree = findWorkspaceChild(treeName)
    if not leafTree(tree) then return false end
    if not objectsLoaded then
        -- 置き場所を戻し終える前（起動してすぐ）は、同じ名前の山を先に作らないように待ってもらう（Codex 1 巡目）
        setResult(player, "PickupFailed:Loading")
        return true
    end
    if heldBlocksByPlayer[player] then
        setResult(player, "PickupFailed:AlreadyHolding")
        return true
    end
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        setResult(player, "PickupFailed:NoBody")
        return true
    end
    if snowHidden() then
        setResult(player, "PickupFailed:NoLeaves:" .. treeName .. ":snow")
        return true
    end
    syncSeason() -- 残りを見る前に（年が替わった直後に持った分が、次の見回りで消えないように）
    local left, avail = remaining(tree)
    if left <= 0 then
        -- 「集め終わった」は、持てる数があって残りが無いときだけ（木の下の落ち葉の物の Why と同じ決め方）
        setResult(player, "PickupFailed:NoLeaves:" .. treeName .. ":" .. (avail > 0 and "taken" or "season"))
        return true
    end
    local dx, dz = hrp.Position.X - tree.Position.X, hrp.Position.Z - tree.Position.Z
    if math.sqrt(dx * dx + dz * dz) > 4.5 then
        if walked then
            setResult(player, "PickupFailed:OutOfRange")
            return true
        end
        walkThen(player, "Pickup", approachGoal(player, { tree }, 0.5), function() pickLeaves(player, inputData, true) end)
        return true
    end
    local piece = createPile(nextPileName(), hrp.Position + HOLD_OFFSET, {
        amount = 1, tone = tonumber(tree:GetAttribute("Leaf")) == 0 and 5 or (tonumber(tree:GetAttribute("LeafTone")) or 0) })
    if not piece then
        setResult(player, "PickupFailed:NoBody")
        return true
    end
    taken[treeName] = (taken[treeName] or 0) + 1
    giveToHand(player, piece)
    pcall(applyCarpet, tree)
    setResult(player, "PickupSuccess:Leaves:" .. piece.Name .. ":" .. treeName)
    return true
end
fruitHooks.pickLeaves = function(player, inputData)
    return pickLeaves(player, inputData, false)
end

-- 山を Pickup した（手が届く所まで来ている）。ふたかかえ以上の山からは、ひとかかえ分けて持つ。扱ったら true
fruitHooks.splitLeaves = function(player, block)
    if not piles[block] or amountOf(block) <= 1 then return false end
    if not objectsLoaded then return false end -- 置き場所を戻し終える前は、新しい名前の山を作らない（山ごと持つ）
    local hrp = getHumanoidRootPart(player)
    if not hrp then return false end
    local piece = createPile(nextPileName(), hrp.Position + HOLD_OFFSET, {
        amount = 1, tone = block:GetAttribute("Tone"), madeAt = block:GetAttribute("MadeAt"), stage = block:GetAttribute("Stage") })
    if not piece then return false end
    wet[piece] = wet[block]
    piece:SetAttribute("MoldAt", block:GetAttribute("MoldAt"))
    resize(block, amountOf(block) - 1)
    applyPile(block)
    applyPile(piece)
    giveToHand(player, piece)
    setResult(player, "PickupSuccess:LeafSplit:" .. piece.Name .. ":" .. block.Name)
    return true
end

-- Place の on で指した物が落ち葉の山で、持っているのも落ち葉のとき、重ねられない大きさなら理由（重ねられるなら nil）
fruitHooks.leavesTarget = function(block, part)
    if piles[block] and piles[part] and block ~= part and part:GetAttribute("Stage") ~= "mold" and block:GetAttribute("Stage") ~= "mold"
        and amountOf(block) + amountOf(part) > PILE_MAX then
        return "LeafFull:" .. part.Name
    end
    return nil
end

-- 置き始めた。落ち葉を落ち葉の山の上に置いたなら、置き終わりにひとつの山にする。結果に添える符号を返す
fruitHooks.leavesPlaced = function(block, target)
    if not (piles[block] and target and target.Parent and piles[target] and block ~= target and not isHeldNow(target)
        and target:GetAttribute("Stage") ~= "mold" and block:GetAttribute("Stage") ~= "mold"
        and amountOf(block) + amountOf(target) <= PILE_MAX) then
        return nil
    end
    local a, b = amountOf(target), amountOf(block)
    local name = block.Name
    -- 湿りは、数で分けた平均。色は、違う色を重ねたら混ざった色（9）。作った日は、古い方
    wet[target] = ((wet[target] or 0) * a + (wet[block] or 0) * b) / (a + b)
    if target:GetAttribute("Tone") ~= block:GetAttribute("Tone") then target:SetAttribute("Tone", 9) end
    local madeA, madeB = tonumber(target:GetAttribute("MadeAt")), tonumber(block:GetAttribute("MadeAt"))
    if madeA and madeB and madeB < madeA then target:SetAttribute("MadeAt", madeB) end
    -- 道具の側（programs/garden/_look.py）が、消えた山を「重ねました」と書くための名前（新しい順に 8 つまで）
    local names = { name }
    for n in string.gmatch(tostring(target:GetAttribute("Merged") or ""), "[^,]+") do
        if #names < 8 and n ~= name then table.insert(names, n) end
    end
    target:SetAttribute("Merged", table.concat(names, ","))
    piles[block] = nil
    wet[block] = nil
    destroyBlock(block) -- 置いている途中の物の並びからも外れる
    resize(target, a + b)
    applyPile(target)
    return "LeafMerge:" .. target.Name .. ":" .. name
end

-- 置き終わった山の説明を、いまの様子に合わせる
fruitHooks.leavesAfterPlace = function(block)
    if piles[block] and block.Parent then applyPile(block) end
end

-- 木を模様替えで動かした: 木の下の落ち葉も、木の今の場所へ
fruitHooks.leavesFollow = function(tree)
    if leafTree(tree) then pcall(applyCarpet, tree) end
end

fruitHooks.leavesText = textOf

-- 家の窓の文
fruitHooks.leavesWindow = function()
    local bloom, pile, carpet = false, false, false
    for p in pairs(piles) do
        if p.Parent and p:GetAttribute("AtHome") ~= true and not isHeldNow(p) then
            if p:GetAttribute("Bloom") == true then
                bloom = true
            elseif p:GetAttribute("Stage") ~= "mold" and amountOf(p) >= 2 and p:GetAttribute("Snowy") ~= true then
                pile = true
            end
        end
    end
    for _, name in ipairs({ "Tree_1", "Tree_2" }) do
        local c = carpets[name]
        if c and c.Parent and c:GetAttribute("Absent") ~= true and c:GetAttribute("Old") ~= true
            and (tonumber(c:GetAttribute("Amount")) or 0) >= 3 then
            carpet = true
        end
    end
    -- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。木の下の落ち葉（carpet）は、
    -- 庭の木の一文（textHooks.treeWindow）にまとめるので、真偽だけを二つ目に返す
    -- 朽ちた落ち葉の花と、落ち葉の山の両方があれば、両方書く（並びで返す）
    local F = textHooks.fact
    local out = {}
    if bloom then table.insert(out, F(4, "plants", "朽ちた落ち葉のあいだには", "小さな花が咲いている", "小さな花が咲き")) end
    if pile then table.insert(out, F(4, "plants", "庭には", "落ち葉の山がある", "落ち葉の山があり")) end
    return out, carpet
end

-- 確かめ用（DebugFruit から呼ぶ）
fruitHooks.leavesDebug = function(d)
    if tonumber(d.leafTaken) then
        for k in pairs(taken) do taken[k] = nil end
    end
    for pile in pairs(piles) do
        if pile.Parent then
            if tonumber(d.pileAge) then
                pile:SetAttribute("MadeAt", (tonumber(pile:GetAttribute("MadeAt")) or os.time()) - tonumber(d.pileAge) * 86400)
            end
            if tonumber(d.moldAge) and tonumber(pile:GetAttribute("MoldAt")) then
                pile:SetAttribute("MoldAt", tonumber(pile:GetAttribute("MoldAt")) - tonumber(d.moldAge) * 86400)
            end
            if tonumber(d.pileWet) then
                local v = clampValue(tonumber(d.pileWet), 0, 1)
                wet[pile] = v > 0 and v or nil
            end
        end
    end
    tick()
end

objectKinds.LeafPile = {
    create = function(item, pos)
        return createPile(item.name, pos, { amount = item.amount, tone = item.tone, madeAt = item.madeAt, stage = item.stage })
    end,
    extra = function(part, item)
        item.amount = amountOf(part)
        item.tone = tonumber(part:GetAttribute("Tone"))
        item.madeAt = tonumber(part:GetAttribute("MadeAt"))
        item.stage = part:GetAttribute("Stage")
        item.moldAt = tonumber(part:GetAttribute("MoldAt"))
        item.wet = wet[part] or 0
    end,
    restore = function(part, item)
        piles[part] = true
        local v = tonumber(item.wet) or 0
        wet[part] = v > 0 and v <= 1 and v or nil
        -- 同じ名前の物がもうあって create を通らなかったときも、残した値に合わせる（Codex 1 巡目）
        part:SetAttribute("MadeAt", tonumber(item.madeAt) or tonumber(part:GetAttribute("MadeAt")) or os.time())
        part:SetAttribute("Stage", item.stage == "mold" and "mold" or "pile")
        part:SetAttribute("Tone", clampValue(math.floor(tonumber(item.tone) or 0), 0, 9))
        if tonumber(item.moldAt) then part:SetAttribute("MoldAt", tonumber(item.moldAt)) end
        resize(part, tonumber(item.amount) or 1)
        applyPile(part)
    end,
}
objectsExtra.leaves = {
    save = function()
        local out = {}
        for k, n in pairs(taken) do out[k] = n end
        return { counter = counter, season = season, taken = out }
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        counter = math.max(counter, tonumber(v.counter) or 0)
        season = tonumber(v.season) or season
        if type(v.taken) == "table" then
            for k in pairs(taken) do taken[k] = nil end
            for k, n in pairs(v.taken) do
                if type(k) == "string" and tonumber(n) and tonumber(n) > 0 then taken[k] = math.floor(tonumber(n)) end
            end
        end
    end,
}

task.spawn(function()
    -- 置き場所を戻し終えてから始める（その秋に持っていった数が戻る前に、木の下の落ち葉を出さない）
    while not objectsLoaded do
        task.wait(1)
    end
    local said = false
    while true do
        local ok, err = pcall(tick)
        if not ok and not said then
            said = true
            textHooks.problem("LeavesError", tostring(err))
        end
        task.wait(5)
    end
end)
end)()

--------------------------------------------------------------------------------
-- 畑と種まき（2026-11-23 カノン「畑を置くか。移動可能な形で」。「置いておくと、天気と季節が仕上げる」の五つ目）
--------------------------------------------------------------------------------
-- 庭に畑（Field。木の枠に土を入れた物）を 1 つ置く。物置から出した種を上に置いておくと、暖かくなったころに芽を出す。
-- 種は 3 種類: ひまわりの種（Seeds_N。餌台に置く種と同じ物）・朝顔の種（AsagaoSeeds_N）・かぼちゃの種（PumpkinSeeds_N）。
-- - 「置いた物は、次に来たときも同じ場所にある」の約束の、二つ目の例外（一つ目は餌台）: 芽を出すのは、**畑の上にある種だけ**。
--   地面やほかの物の上に置いた種は、そのまま残る。花壇には混ぜない（花壇の花は、暦と本物の天気でもう決まっている）。
-- - 畑には、株の育つ場所が 4 つ並んでいる。種は、畑の上に置いて 2 日たつと、空いている場所で芽を出す
--   （芽を出すのは、その種の時期の始まり〜7月8日の間・花が雪に隠れる積雪が無いとき。それより後に置いた種は、次の春まで種のまま待つ）。
--   先に置いた種から順に、場所を取る（まだ芽を出せない種も、場所は取っておく）。場所が足りない種は、種のまま畑の上に残り、場所が空いたら芽を出す。
--   株の箱（当たらない）は細くしてある（幅 0.4 まで）: 株が 4 つ育っていても、その間や手前に種を置けるように。
-- - 株の段階は庭の場所の暦で決まる（株ごとに 0〜5 日遅らせる。属性 CropShift）。属性 CropStage に載せる（絵と説明が同じ値を見る）:
--     ひまわり: sprout 芽（5月25日〜）・young 苗（6月14日〜）・bud つぼみ（7月9日〜）・bloom 花（7月29日〜）・seed 種（9月1日〜）・dry 枯れた茎（10月1日〜）
--     朝顔:     sprout 芽（5月20日〜）・vine つる（6月15日〜）・bud つぼみ（7月10日〜）・bloom 花（7月25日〜）・seed 種（9月20日〜）・dry 枯れたつる（10月15日〜）
--     かぼちゃ: sprout 芽（5月25日〜）・vine つる（6月20日〜）・flower 花（7月10日〜）・fruit 小さな実（8月1日〜）・grown 大きな実（8月25日〜）・
--               ripe 熟す（9月15日〜）・dry 枯れたつる（10月10日〜）
--   遅く出た芽は、芽が出てからの日数で段階を抑える（ひまわりの節と同じ）。
-- - 朝顔の花は、朝のうちだけ開く（空の計算で、日が東にある間。属性 Open）。
-- - かぼちゃは、熟すと実（Pumpkin_N。持てる物）がつるから離れて、畑の上（ふさがっていれば、畑のそばの地面）に残る（株ごとに 1〜2 個）。
--   実は、ずっと残る。
-- - ひまわりと朝顔は、枯れると種をひとつ畑に落とす（Seeds_N / AsagaoSeeds_N。属性 DroppedBy）。その種は、次の春にまた芽を出す。
--   種を Pickup で持っていけば、その場所は空く（次に何をまくかは、柚月が決める）。
-- - 枯れた株は、次の年の 4月10日から、雪が消えていれば土に還る。
-- 決まり:
-- - 世話は要らない（水やり・期限は作らない）。まかなかったこと・収穫しなかったことは、どこにも書かない。
-- - 株には当たり判定が無い（歩く道をふさがない）。株は畑と一緒に動く（畑を Relocate すると、株も、上に載っている物も動く）。
-- - 柚月が読む文に、空の畑のことは書かない（「まかなければ」と思わせない）。
-- - 最初の置き場所は、決めておいた所（家の正面から見える、花壇の奥）。そこに物があれば、近くの空いている所。
--   芝生の中に空いている所がひとつも無ければ、畑を出さずに待つ（見回りのたびに、もう一度探す。ふさがっている所へは出さない。Codex 1 巡目）。
--   畑は、置き場所が決まるまで、地面のずっと下（y = -60）に置いておく（保存に畑の分が無い最初の起動で、決めておいた所にある物を
--   押しのけないように。当たりを切っておく形では、そこに置いてあった木箱が押し出された＝2026-11-23 の試しの庭）。
--   保存に畑の分があるときは、物を放す前に地面の上へ上げる（上に載っている種が落ちない）。
-- - 株・種を置いた時刻・芽を出した種の名前は、"objects" の extra.field に残す。
-- 確かめ用: DebugFruit {sowAge = 日}（畑の上の種を置いた日をさかのぼらせる）・{cropAge = 日}（株の芽が出た日をさかのぼらせる）・
--   {fieldOpen = true / false / "auto"}（朝顔の花の開閉を決め打ち）
;(function()
local FIELD_SIZE = Vector3.new(5.0, 0.5, 2.2)
local FIELD_HOME = { -9, -10 }
local SLOT_X = { -1.8, -0.6, 0.6, 1.8 } -- 株の育つ場所（畑の真ん中から、長い向きへ）
local BETWEEN_X = { -1.2, 0, 1.2 }
local SEED_SIZE = Vector3.new(0.7, 0.24, 0.7)
local PUMPKIN_SIZE = Vector3.new(0.7, 0.55, 0.7)
local FRUIT_Z = { 0.72, -0.72 } -- かぼちゃの実の場所（株から、畑の短い向きへ）
local SEEDS_MAX_UP = 3
local SOW_SETTLE = 2 * 86400
local SPROUT_UNTIL = 189 -- 7月8日。これより後は、次の年まで待つ
local OLD_DAYS = 270 -- 芽が出てからこの日数たった株は、去年の株
local CLEAR_FROM = 100 -- 4月10日
local FORCE_DAYS = 330 -- 積雪が分からないままでも、ここまでたてば片付ける
local AGE_CAP = { { 12, 1 }, { 30, 2 }, { 48, 3 } } -- 芽が出てからの日数がこれ未満なら、この段階まで
local CROPS = {
    sunflower = { prefix = "FieldSunflower_", ja = "ひまわり", width = 0.3, drops = "Seeds",
        stages = { { 145, "sprout", 0.3 }, { 165, "young", 0.9 }, { 190, "bud", 1.7 }, { 210, "bloom", 2.2 }, { 244, "seed", 2.2 }, { 274, "dry", 2.0 } } },
    asagao = { prefix = "Asagao_", ja = "朝顔", width = 0.4, drops = "AsagaoSeeds",
        stages = { { 140, "sprout", 0.25 }, { 166, "vine", 1.0 }, { 191, "bud", 1.8 }, { 206, "bloom", 1.8 }, { 263, "seed", 1.8 }, { 288, "dry", 1.8 } } },
    pumpkin = { prefix = "PumpkinVine_", ja = "かぼちゃ", width = 0.4,
        stages = { { 145, "sprout", 0.2 }, { 171, "vine", 0.4 }, { 191, "flower", 0.5 }, { 213, "fruit", 0.5 }, { 237, "grown", 0.55 },
            { 258, "ripe", 0.55 }, { 283, "dry", 0.35 } } },
}
local SEED_CROP = { Seeds = "sunflower", AsagaoSeeds = "asagao", PumpkinSeeds = "pumpkin" } -- 種の役 -> 育つ物
local SEED_JA = { Seeds = "ひまわりの種", AsagaoSeeds = "朝顔の種", PumpkinSeeds = "かぼちゃの種" }
local SEED_COLOR = { AsagaoSeeds = Color3.fromRGB(52, 46, 44), PumpkinSeeds = Color3.fromRGB(226, 208, 164) }
local TONE_JA = { "青い", "紫の", "桃色の" }

local plants = {} -- 株 -> true
local sown = {} -- 畑の上にある種の名前 -> 畑の上にあるのを最初に見た時刻
local sownPos = {} -- 畑の上にある種の名前 -> 前の見回りで見た場所 { lx, lz }（動いた種は、置き直した物として数え直す）
local sprouted = {} -- 芽を出した種の名前（新しい順に 8 つまで）。畑の属性 Sprouted に載せる（道具の側が「芽を出しました」と書く）
local counters = { sunflower = 0, asagao = 0, pumpkin = 0, fruit = 0 }
local placed = false -- 最初の置き場所を決め終えたか
local ready = false -- 畑が地面の上に出て、見回りを始めてよいか
local debugOpen = nil
local PARK_Y = -60 -- 置き場所が決まるまで、畑を置いておく高さ（野原の下。何も無い所）

local parked = placeStatic("Field", FIELD_SIZE, Vector3.new(FIELD_HOME[1], PARK_Y, FIELD_HOME[2]), "Field", Color3.fromRGB(176, 122, 79))
parked:SetAttribute("Absent", true) -- 地面の下にある間は、見回しの一覧に出さない

local function fieldPart()
    return findWorkspaceChild("Field")
end

-- 地面の下に置いてある畑を、いまの x・z・向きのまま、地面の上へ上げる
local function raise(f)
    if f.Position.Y < 0 then
        f.CFrame = CFrame.new(f.Position.X, FIELD_SIZE.Y / 2, f.Position.Z) * CFrame.Angles(0, yawOf(f), 0)
    end
    if f:GetAttribute("Absent") ~= nil then f:SetAttribute("Absent", nil) end
end

local function hashOf(text)
    local h = 7
    for c in string.gmatch(tostring(text), ".") do h = (h * 31 + string.byte(c)) % 1000003 end
    return h
end

local function heldNow(part)
    for _, hb in pairs(heldBlocksByPlayer) do
        if hb == part then return true end
    end
    return false
end

-- 畑の向きに合わせた場所（lx: 長い向き・lz: 短い向き・ly: 畑の真ん中からの高さ）
local function axes(f)
    local fr = CFrame.Angles(0, yawOf(f), 0)
    return fr.RightVector, fr.LookVector
end
local function toWorld(f, lx, ly, lz)
    local right, look = axes(f)
    local p = f.Position
    return Vector3.new(p.X + right.X * lx - look.X * lz, p.Y + ly, p.Z + right.Z * lx - look.Z * lz)
end
local function toLocal(f, pos)
    local right, look = axes(f)
    local dx, dz = pos.X - f.Position.X, pos.Z - f.Position.Z
    return dx * right.X + dz * right.Z, pos.Y - f.Position.Y, -(dx * look.X + dz * look.Z)
end

local function nextName(prefix)
    local n = 0
    for _, child in ipairs(Workspace:GetChildren()) do
        local k = tonumber(string.match(child.Name, "^" .. prefix .. "(%d+)$"))
        if k and k > n then n = k end
    end
    return prefix .. (n + 1)
end

-- 同じ名前の種を新しく出したら、「芽を出した種」の名前から外す（道具の側が、新しい種を「芽を出しました」と書かないように）
local function forgetSprouted(name)
    for i = #sprouted, 1, -1 do
        if sprouted[i] == name then table.remove(sprouted, i) end
    end
    local f = fieldPart()
    if f then f:SetAttribute("Sprouted", table.concat(sprouted, ",")) end
end
local feederSeeds = snowHooks.createSeeds
snowHooks.createSeeds = function(name, pos)
    forgetSprouted(name)
    return feederSeeds(name, pos)
end

-- 朝顔の種・かぼちゃの種（ひとつかみ分。ひまわりの種と同じ大きさ）
local function createFieldSeeds(name, pos, role)
    forgetSprouted(name)
    local p = Instance.new("Part")
    p.Name = name
    p.Size = SEED_SIZE
    p.Position = pos
    p.Anchored = false
    p.Material = Enum.Material.SmoothPlastic
    p.Color = SEED_COLOR[role] or Color3.fromRGB(74, 66, 60)
    p.CustomPhysicalProperties = PhysicalProperties.new(1.2, 0.95, 0.0, 1.0, 1.0)
    setPickupMetadata(p, "Seed", role)
    p.Parent = Workspace
    trackedBlocks[p] = true
    return p
end
fruitHooks.createFieldSeeds = createFieldSeeds

local function createPumpkin(name, pos)
    local p = Instance.new("Part")
    p.Name = name
    p.Size = PUMPKIN_SIZE
    p.Position = pos
    p.Anchored = false
    p.Material = Enum.Material.SmoothPlastic
    p.Color = Color3.fromRGB(232, 128, 44)
    p.CustomPhysicalProperties = PhysicalProperties.new(1.0, 0.9, 0.05, 1.0, 1.0)
    setPickupMetadata(p, "Pumpkin", "Pumpkin")
    p.Parent = Workspace
    trackedBlocks[p] = true
    local n = tonumber(string.match(name, "^Pumpkin_(%d+)$"))
    if n and n > counters.fruit then counters.fruit = n end
    return p
end

-- 落とした種・離れた実の印（どの株からか。道具の側が「種を落としました」「実が熟しました」と書く）は、保存にも残す
local function keepMark(attr, key)
    return function(part, item) item[key] = part:GetAttribute(attr) end,
        function(part, item)
            if type(item[key]) == "string" then part:SetAttribute(attr, item[key]) end
        end
end
objectKinds.AsagaoSeeds = {
    create = function(item, pos) return createFieldSeeds(item.name, pos, "AsagaoSeeds") end,
}
objectKinds.AsagaoSeeds.extra, objectKinds.AsagaoSeeds.restore = keepMark("DroppedBy", "droppedBy")
objectKinds.PumpkinSeeds = {
    create = function(item, pos) return createFieldSeeds(item.name, pos, "PumpkinSeeds") end,
}
objectKinds.Pumpkin = {
    create = function(item, pos) return createPumpkin(item.name, pos) end,
}
objectKinds.Pumpkin.extra, objectKinds.Pumpkin.restore = keepMark("GrownOn", "grownOn")
-- ひまわりの種（餌台の節の物）にも、畑の株が落とした印を残す
if objectKinds.Seeds and objectKinds.Seeds.extra == nil and objectKinds.Seeds.restore == nil then
    objectKinds.Seeds.extra, objectKinds.Seeds.restore = keepMark("DroppedBy", "droppedBy")
end

-- 畑の上にある種（手に持っている物・家の中の物は数えない）。{ part, lx } の並び。名前の順。
-- 芽を出してよいのは、畑の上の種だけ（「置いた物はそのまま」の約束の例外）。だから、餌台と同じで、**迷うときは「数えない」側に倒す**。
-- 数えるのは、真ん中が畑の上にあって、下に「種でない物」も「数えなかった種」も無い種（土にじかに置いた種と、その上に重ねた種）。
-- 「下にある」は、相手の真ん中が自分の真ん中より低く、上から見た箱（向きを見た外接箱）が少しでも重なっていること。
-- 株は当たらない物なので、「種でない物」に入れない
local function seedsOnField()
    local list = {}
    local f = fieldPart()
    if not f or not ready then return list end
    local top = f.Position.Y + f.Size.Y / 2
    local reachX, reachZ = f.Size.X / 2 + 0.1, f.Size.Z / 2 + 0.1
    local seeds, others = {}, {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part ~= f then
            local lx, _, lz = toLocal(f, part.Position)
            local hx, _, hz = halfExtents(part)
            local half = math.max(hx, hz)
            if part.Position.Y + part.Size.Y / 2 > top and part.Position.Y <= top + SEEDS_MAX_UP + 1
                and math.abs(lx) < reachX + 0.5 + half and math.abs(lz) < reachZ + 0.5 + half then
                local role = part:GetAttribute("RenderRole")
                if SEED_CROP[role] then
                    -- 止まっている種だけ（投げられて畑の上を飛んでいる種・置いている途中の種は数えない。Codex 1 巡目）
                    if part:GetAttribute("AtHome") ~= true and not heldNow(part) and not placingNow(part)
                        and part.AssemblyLinearVelocity.Magnitude < 0.5 then
                        table.insert(seeds, {
                            part = part,
                            lx = lx,
                            lz = lz,
                            inside = math.abs(lx) <= reachX and math.abs(lz) <= reachZ
                                and part.Position.Y > top and part.Position.Y <= top + SEEDS_MAX_UP,
                        })
                    end
                elseif role ~= "Animal" and part.CanCollide and not heldNow(part) and not isCharacterPart(part) then
                    table.insert(others, part)
                end
            end
        end
    end
    local function underneath(seed, o)
        local sx, _, sz = halfExtents(seed)
        local ox, _, oz = halfExtents(o)
        return o.Position.Y < seed.Position.Y
            and math.abs(seed.Position.X - o.Position.X) < sx + ox
            and math.abs(seed.Position.Z - o.Position.Z) < sz + oz
    end
    table.sort(seeds, function(a, b) return a.part.Position.Y < b.part.Position.Y end)
    local notOnField = {}
    for _, s in ipairs(seeds) do
        local blocked = not s.inside
        local floating = false
        if not blocked then
            for _, o in ipairs(others) do
                if underneath(s.part, o) then
                    blocked = true
                    break
                end
            end
        end
        if not blocked then
            for _, o in ipairs(notOnField) do
                if underneath(s.part, o) then
                    blocked = true
                    break
                end
            end
        end
        if not blocked then
            -- 土の上か、数えた種の上に載っている種だけ（真上に投げた種が、いちばん高い所で止まって見えるときも数えない。Codex 2 巡目）
            local _, hy = halfExtents(s.part)
            local bottom = s.part.Position.Y - hy
            local rests = bottom <= top + 0.15
            if not rests then
                for _, o in ipairs(list) do
                    local _, oy = halfExtents(o.part)
                    if underneath(s.part, o.part) and math.abs(bottom - (o.part.Position.Y + oy)) <= 0.15 then
                        rests = true
                        break
                    end
                end
            end
            if not rests then floating = true end
        end
        -- 宙にある種（何にも載っていない種）は、数えないだけで、「数えなかった種」の並びには入れない
        -- （そばを飛ぶ種のせいで、重ねた上の種を数え落とさないように。Codex 3 巡目）
        if blocked then
            table.insert(notOnField, s.part)
        elseif not floating then
            table.insert(list, s)
        end
    end
    table.sort(list, function(a, b) return a.part.Name < b.part.Name end)
    return list
end

local function plantAt(slot)
    for s in pairs(plants) do
        if s.Parent and tonumber(s:GetAttribute("Slot")) == slot then return s end
    end
    return nil
end

-- 空いている場所（株が無く、claimed にも入っていない所）のうち、lx にいちばん近い所。無ければ nil
local function freeSlot(lx, claimed)
    local best, bestDist = nil, math.huge
    for i, x in ipairs(SLOT_X) do
        if not plantAt(i) and not (claimed and claimed[i]) then
            local d = math.abs((tonumber(lx) or 0) - x)
            if d < bestDist then best, bestDist = i, d end
        end
    end
    return best
end

-- 朝のうちか（朝顔の花が開いている間）: 夜明けから、日が東にある間
local function morningNow()
    if debugOpen ~= nil then return debugOpen end
    if skyNow == nil or skyNow.DayPhase == nil then return false end
    if skyNow.DayPhase == "dawn" then return true end
    return skyNow.DayPhase == "day" and (tonumber(skyNow.SunAzimuth) or 360) < 165
end

-- いまの段階・高さ・芽が出てからの日数
local function stageOf(s)
    local crop = CROPS[s:GetAttribute("Crop")] or CROPS.sunflower
    local st = crop.stages
    local age = (os.time() - (tonumber(s:GetAttribute("SproutedAt")) or os.time())) / 86400
    local n = #st
    if age < OLD_DAYS then
        local d = (fruitHooks.seasonDay() - (tonumber(s:GetAttribute("CropShift")) or 0) - 1) % 365 + 1
        local at = 0
        for i, e in ipairs(st) do
            if d >= e[1] then at = i end
        end
        if at > 0 then
            n = at
        elseif age < 100 then
            n = 1 -- 芽が出たばかりなのに日付が時期の前に見える（時計のずれ）ときは、芽のまま
        end -- それ以外で時期の前は、去年の株（枯れた姿）
        for _, cap in ipairs(AGE_CAP) do
            if age < cap[1] and n > cap[2] then
                n = cap[2]
                break
            end
        end
    end
    return st[n][2], st[n][3], age
end

-- 株を、畑のいまの場所に合わせる（段階・高さ・朝顔の花の開閉も）
local function applyStage(s)
    local stage, h, age = stageOf(s)
    if s:GetAttribute("CropStage") ~= stage then s:SetAttribute("CropStage", stage) end
    local open = s:GetAttribute("Crop") == "asagao" and stage == "bloom" and morningNow()
    if (s:GetAttribute("Open") == true) ~= open then s:SetAttribute("Open", open) end
    local f = fieldPart()
    local crop = CROPS[s:GetAttribute("Crop")] or CROPS.sunflower
    if f then
        local slot = tonumber(s:GetAttribute("Slot")) or 1
        local pos = toWorld(f, SLOT_X[slot] or 0, f.Size.Y / 2 + h / 2, 0)
        local yaw = yawOf(f)
        if math.abs(s.Size.Y - h) > 0.001 or (s.Position - pos).Magnitude > 0.001 or math.abs(yawOf(s) - yaw) > 0.001 then
            s.Size = Vector3.new(crop.width, h, crop.width)
            s.CFrame = CFrame.new(pos) * CFrame.Angles(0, yaw, 0)
        end
    end
    return stage, age
end

local function createPlant(name, cropKey, slot, at, shift, opt)
    local crop = CROPS[cropKey]
    slot = tonumber(slot)
    if not crop or not slot or not SLOT_X[slot] or not fieldPart() then return nil end
    if findWorkspaceChild(name) or plantAt(slot) then return nil end
    opt = type(opt) == "table" and opt or {}
    local s = Instance.new("Part")
    s.Name = name
    s.Anchored = true
    s.CanCollide = false
    s.Material = Enum.Material.SmoothPlastic
    s.Color = Color3.fromRGB(96, 160, 70)
    s.Size = Vector3.new(crop.width, crop.stages[1][3], crop.width)
    s:SetAttribute("RenderRole", "FieldPlant")
    s:SetAttribute("Crop", cropKey)
    s:SetAttribute("PropSeed", name) -- 絵の側が、葉の並び・花の向きを決める種
    s:SetAttribute("Slot", slot)
    s:SetAttribute("SproutedAt", tonumber(at) or os.time())
    s:SetAttribute("CropShift", tonumber(shift) or 0)
    if cropKey == "asagao" then
        s:SetAttribute("Tone", tonumber(opt.tone) or (hashOf(name) % 3 + 1))
    end
    if cropKey == "pumpkin" then
        s:SetAttribute("Fruits", tonumber(opt.fruits) or (hashOf(name) % 2 + 1))
        s:SetAttribute("FruitsMade", tonumber(opt.made) or 0)
    end
    if opt.dropped == true then s:SetAttribute("Dropped", true) end
    s.Parent = Workspace
    plants[s] = true
    applyStage(s)
    local n = tonumber(string.match(name, "^" .. crop.prefix .. "(%d+)$"))
    if n and n > (counters[cropKey] or 0) then counters[cropKey] = n end
    return s
end

-- その場所（箱）に、当たる物があるか（株・畑そのものは見ない）
local function spotBlocked(f, pos, size)
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { f, findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow") }
    local rot = CFrame.Angles(0, yawOf(f), 0)
    for _, hit in ipairs(Workspace:GetPartBoundsInBox(CFrame.new(pos) * rot, size, params)) do
        if hit:IsA("BasePart") and (hit.CanCollide or isCharacterPart(hit)) then return true end
    end
    return false
end

-- 枯れた株が種を落とす・熟したかぼちゃの実がつるから離れる。置く所がふさがっている間は、次の見回りでもう一度見る。
-- 返り値: まだ離せていない実・落とせていない種があるか
local function harvest(s, stage)
    local f = fieldPart()
    local cropKey = s:GetAttribute("Crop")
    local crop = CROPS[cropKey]
    if not f or not crop then return false end
    local slot = tonumber(s:GetAttribute("Slot")) or 1
    local x = SLOT_X[slot] or 0
    local pending = false
    if crop.drops and stage == "dry" and s:GetAttribute("Dropped") ~= true then
        local done = false
        -- 株の足もと → 手前 → 奥 → 隣との間 → 畑のほかの所 → 畑の手前・奥の地面、の順に、空いている所へ落とす
        -- （畑の端からはみ出す所は見ない。足もとを木箱で覆われた株が、種を落とせずに、いつまでも場所をふさがないように。Codex 1 巡目）
        local soilY = f.Size.Y / 2 + SEED_SIZE.Y / 2 + 0.02
        local groundY = -f.Size.Y / 2 + 0.05 + SEED_SIZE.Y / 2 + 0.02
        local outZ = f.Size.Z / 2 + SEED_SIZE.Z / 2 + 0.25
        local cands = { { x, soilY, 0 }, { x, soilY, FRUIT_Z[1] }, { x, soilY, FRUIT_Z[2] }, { x + 0.6, soilY, 0 }, { x - 0.6, soilY, 0 } }
        for _, ox in ipairs(SLOT_X) do
            for _, oz in ipairs({ 0, FRUIT_Z[1], FRUIT_Z[2] }) do table.insert(cands, { ox, soilY, oz }) end
        end
        table.insert(cands, { x, groundY, outZ })
        table.insert(cands, { x, groundY, -outZ })
        for _, c in ipairs(cands) do
            local pos = toWorld(f, c[1], c[2], c[3])
            if math.abs(c[1]) <= f.Size.X / 2 - SEED_SIZE.X / 2 - 0.1 and not spotBlocked(f, pos, SEED_SIZE) then
                local name = nextName(crop.drops .. "_")
                local seed = crop.drops == "Seeds" and snowHooks.createSeeds(name, pos) or createFieldSeeds(name, pos, crop.drops)
                if seed then
                    seed.CFrame = CFrame.new(pos) * CFrame.Angles(0, yawOf(f), 0)
                    seed:SetAttribute("DroppedBy", s.Name)
                    s:SetAttribute("Dropped", true)
                    done = true
                end
                break
            end
        end
        if not done then pending = true end
    end
    if cropKey == "pumpkin" and (stage == "ripe" or stage == "dry") then
        local total = tonumber(s:GetAttribute("Fruits")) or 1
        local made = tonumber(s:GetAttribute("FruitsMade")) or 0
        while made < total do
            -- 実の付いていた所 → 株の反対側 → 畑の手前・奥の地面、の順に、空いている所へ置く
            local z1 = FRUIT_Z[made + 1] or FRUIT_Z[1]
            local onSoil = f.Size.Y / 2 + PUMPKIN_SIZE.Y / 2 + 0.02
            local onGround = -f.Size.Y / 2 + 0.05 + PUMPKIN_SIZE.Y / 2 + 0.02
            local out = f.Size.Z / 2 + PUMPKIN_SIZE.Z / 2 + 0.25
            local pos = nil
            for _, c in ipairs({ { onSoil, z1 }, { onSoil, -z1 }, { onGround, z1 > 0 and out or -out }, { onGround, z1 > 0 and -out or out } }) do
                local q = toWorld(f, x, c[1], c[2])
                if not spotBlocked(f, q, PUMPKIN_SIZE) then
                    pos = q
                    break
                end
            end
            if not pos then
                pending = true
                break
            end
            local fruit = nil
            for _ = 1, 20 do
                counters.fruit = counters.fruit + 1
                if not findWorkspaceChild("Pumpkin_" .. counters.fruit) then
                    fruit = createPumpkin("Pumpkin_" .. counters.fruit, pos)
                    break
                end
            end
            if not fruit then
                pending = true
                break
            end
            fruit.CFrame = CFrame.new(pos) * CFrame.Angles(0, yawOf(f), 0)
            fruit:SetAttribute("GrownOn", s.Name)
            made = made + 1
            s:SetAttribute("FruitsMade", made)
        end
    end
    return pending
end

-- 最初の置き場所を決めて、畑を地面の上に出す（置き場所を戻し終えてから呼ぶ）
local function settle()
    local f = fieldPart()
    if not f then return end
    if not placed then
        local STILL = { Pond = true, PathStone = true, Sunflower = true, YuzuSprout = true }
        local function free(x, z)
            local params = OverlapParams.new()
            params.FilterType = Enum.RaycastFilterType.Exclude
            params.FilterDescendantsInstances = { f, findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow") }
            for _, hit in ipairs(Workspace:GetPartBoundsInBox(CFrame.new(x, 1.2, z), Vector3.new(FIELD_SIZE.X + 1.2, 2.4, FIELD_SIZE.Z + 1.2), params)) do
                if hit:IsA("BasePart") and (hit.CanCollide or isCharacterPart(hit) or STILL[hit:GetAttribute("RenderRole")]) then
                    return false
                end
            end
            return true
        end
        local x, z = FIELD_HOME[1], FIELD_HOME[2]
        local found = free(x, z)
        if not found then
            -- 芝生の中（柵の内側）を 1 きざみの升目で、決めておいた所に近い順に見る
            -- （決めておいた所から伸ばした線の上だけを見ると、線と線の間の空いている所を見落とす。Codex 2 巡目）
            local cands = {}
            for cx = -16, 16 do
                for cz = -21, 6 do
                    table.insert(cands, { cx, cz, (cx - FIELD_HOME[1]) ^ 2 + (cz - FIELD_HOME[2]) ^ 2 })
                end
            end
            table.sort(cands, function(a, b)
                if a[3] ~= b[3] then return a[3] < b[3] end
                if a[1] ~= b[1] then return a[1] < b[1] end
                return a[2] < b[2]
            end)
            for _, c in ipairs(cands) do
                if free(c[1], c[2]) then
                    x, z = c[1], c[2]
                    found = true
                    break
                end
            end
        end
        -- 空いている所が無いときは、畑を出さない（地面の下に置いたまま。次の見回りで、もう一度探す）
        if not found then return end
        f.CFrame = CFrame.new(x, FIELD_SIZE.Y / 2, z)
        placed = true
    end
    raise(f)
    ready = true
end

local function refresh()
    local f = fieldPart()
    if not f then return end
    local text = table.concat(sprouted, ",")
    if f:GetAttribute("Sprouted") ~= text then f:SetAttribute("Sprouted", text) end
end

local function tick()
    local f = fieldPart()
    if not f or not ready then return end
    -- いまの積雪が分からないうちは、芽を出さない・枯れた株を片付けない（ひまわりの節と同じ）
    local fresh = knownWeather()
    local cover = fresh and snowCover(fresh) or nil
    local clear = cover ~= nil and cover < SNOW_HIDE_FROM
    local day = (fruitHooks.seasonDay() - 1) % 365 + 1
    local now = os.time()
    local old = {}
    for s in pairs(plants) do
        if not s.Parent then
            plants[s] = nil
        else
            local stage, age = applyStage(s)
            if age >= OLD_DAYS and ((clear and day >= CLEAR_FROM) or (cover == nil and age >= FORCE_DAYS)) then
                table.insert(old, s)
            else
                harvest(s, stage)
            end
        end
    end
    -- 去年の株を土に還す。まだ落としていない種・離していない実があれば、先にそれを済ませる
    -- （庭が秋のあいだ止まっていた年も、種と実が残るように）。置く所がふさがっている間は、株を残して待つ
    table.sort(old, function(a, b) return a.Name < b.Name end)
    for _, s in ipairs(old) do
        if not harvest(s, "dry") then
            plants[s] = nil
            s:Destroy()
        end
    end
    -- 畑の上の種: 置いてあるのを最初に見た時刻を覚える。畑の上から無くなった種は忘れる
    local seeds = seedsOnField()
    local seen = {}
    for _, e in ipairs(seeds) do
        local n = e.part.Name
        seen[n] = true
        -- 前の見回りの場所から動いた種は、置き直した物として、置いた時刻を数え直す
        -- （見回りの合間に持って、また置いた種を、前の時刻のまま芽にしない。Codex 1 巡目）
        local was = sownPos[n]
        if not sown[n] or (was and (math.abs(was[1] - e.lx) > 0.3 or math.abs(was[2] - e.lz) > 0.3)) then sown[n] = now end
        sownPos[n] = { e.lx, e.lz }
    end
    for name in pairs(sown) do
        if not seen[name] then
            sown[name] = nil
            sownPos[name] = nil
        end
    end
    if clear and day <= SPROUT_UNTIL then
        -- 先に置いた種から順に、場所を取る。まだ芽を出せない種（置いて 2 日たっていない・時期の前）も、場所は取っておく
        -- （後から置いた種に、先を越されないように。説明の「芽を出す支度をしている」と食い違わないように）
        table.sort(seeds, function(a, b)
            local ta, tb = sown[a.part.Name] or now, sown[b.part.Name] or now
            if ta ~= tb then return ta < tb end
            return a.part.Name < b.part.Name
        end)
        local claimed = {}
        for _, e in ipairs(seeds) do
            local seed = e.part
            local cropKey = SEED_CROP[seed:GetAttribute("RenderRole")]
            local crop = CROPS[cropKey]
            local since = sown[seed.Name] or now
            local shift = hashOf(seed.Name .. ":" .. since) % 6
            local slot = freeSlot(e.lx, claimed)
            if slot then claimed[slot] = true end
            if crop and day >= crop.stages[1][1] + shift and now - since >= SOW_SETTLE then
                if slot then
                    -- 次の番号の名前を別の物が使っていたら、その次の番号で作る。株ができたときだけ、種を無くす
                    local plant = nil
                    for _ = 1, 20 do
                        counters[cropKey] = (counters[cropKey] or 0) + 1
                        plant = createPlant(crop.prefix .. counters[cropKey], cropKey, slot, now, shift, nil)
                        if plant then break end
                    end
                    if plant then
                        table.insert(sprouted, 1, seed.Name)
                        while #sprouted > 8 do table.remove(sprouted, #sprouted) end
                        sown[seed.Name] = nil
                        destroyBlock(seed)
                    end
                end
            end
        end
    end
    refresh()
end

-- 種が、いつ芽を出すか（柚月が読む文のため）:
--   "soon" 時期の間で、場所が空いている・"spring" 次の春・"next" いまは株でふさがっている（株は春に土に還るので、次の春）・
--   "full" 先にまいた種が 4 つあって、場所が足りない。
-- seedName は、畑の上にあるその種の名前（いま置いた種なら nil＝いちばん後。その種の名前を skip に渡して、自分を数えない）
local function sowState(cropKey, seedName, skip)
    local crop = CROPS[cropKey]
    if not crop then return "spring" end
    -- 枯れた株は春に土に還るので、空いている場所に数える
    local free = 0
    for i = 1, #SLOT_X do
        local s = plantAt(i)
        if not s or s:GetAttribute("CropStage") == "dry" then free = free + 1 end
    end
    local mine = seedName and sown[seedName] or nil
    local ahead = 0
    for _, e in ipairs(seedsOnField()) do
        local n = e.part.Name
        if n ~= seedName and n ~= skip then
            local t = sown[n] or os.time()
            if mine == nil or t < mine or (t == mine and seedName ~= nil and n < seedName) then ahead = ahead + 1 end
        end
    end
    if ahead >= #SLOT_X then return "full" end
    if ahead >= free then return "next" end
    -- 置いて 2 日たつ日が、時期の間にあるときだけ（7月7日・8日に置いた種は、次の春。Codex 1 巡目）
    local day = (fruitHooks.seasonDay() - 1) % 365 + 1
    -- 2 日たつ時刻が、今日から何日目か（今日の残りの時間を見る。日数の切り上げでは、7月8日に芽を出せる種を「次の春」と書く。Codex 2 巡目）
    local nowT = os.time()
    local remain = math.max(0, SOW_SETTLE - (nowT - (mine or nowT)))
    local wait = math.floor(((nowT + JST_OFFSET) % 86400 + remain) / 86400)
    if day >= crop.stages[1][1] and day + wait <= SPROUT_UNTIL then return "soon" end
    return "spring"
end
local SOW_JA = {
    soon = "土の中で、芽を出す支度をしている。",
    spring = "春、暖かくなったころに芽を出す。",
    next = "畑の 4 つの場所は、いま株が育っている。この種は、次の春に芽を出す。",
    full = "畑の 4 つの場所は、先にまいた種が使う。この種は、場所が空いたら芽を出す。先にまいた種を Pickup で持っていくと、場所が空く。",
}

-- 物の説明（柚月が読む）
fruitHooks.fieldSeedText = function(part)
    local role = part:GetAttribute("RenderRole")
    local cropKey = SEED_CROP[role]
    if not cropKey then return nil end
    for _, e in ipairs(seedsOnField()) do
        if e.part == part then
            return SEED_JA[role] .. "。畑にまいてある。" .. SOW_JA[sowState(cropKey, part.Name)]
        end
    end
    if role == "Seeds" then return nil end -- ひまわりの種は、餌台の節の文
    return SEED_JA[role] .. "。ひとつかみ分。持てる・置ける。畑（Field）の上に置いておくと、暖かくなったころに芽を出す。"
end

local PLANT_JA = {
    sunflower = {
        sprout = "ひまわりの芽。畑にまいた種が、芽を出した。",
        young = "ひまわりの苗。葉が増えて、伸びてきている。",
        bud = "ひまわり。茎の先に、つぼみが付いている。",
        bloom = "ひまわり。大きな黄色い花が咲いている。",
        seed = "ひまわり。花が終わって、頭に種ができている。",
        dry = "枯れたひまわり。種を落として、冬を越す。春には土に還る。",
    },
    asagao = {
        sprout = "朝顔の芽。畑にまいた種が、芽を出した。",
        vine = "朝顔。つるが伸びて、支柱に巻き付き始めている。",
        bud = "朝顔。つるが支柱の上まで伸びて、つぼみが付いている。",
        seed = "朝顔。花が終わって、丸い実の中に種ができている。",
        dry = "枯れた朝顔のつる。種を落として、冬を越す。春には土に還る。",
    },
    pumpkin = {
        sprout = "かぼちゃの芽。畑にまいた種が、芽を出した。",
        vine = "かぼちゃ。大きな葉を広げて、つるが伸びてきている。",
        flower = "かぼちゃ。つるに、黄色い花が咲いている。",
        fruit = "かぼちゃ。つるに、小さな緑の実が付いている。",
        grown = "かぼちゃ。実が大きくなって、色づき始めている。",
        ripe = "かぼちゃのつる。実が熟した。葉が黄色くなってきている。",
        dry = "枯れたかぼちゃのつる。春には土に還る。",
    },
}
fruitHooks.fieldText = function(part)
    local role = part:GetAttribute("RenderRole")
    if role == "Pumpkin" then
        return "かぼちゃ。畑で実った。持てる・置ける・投げられる・蹴れる。"
    elseif role == "FieldPlant" then
        local cropKey = part:GetAttribute("Crop")
        local stage = part:GetAttribute("CropStage")
        local text = (PLANT_JA[cropKey] or {})[stage]
        if cropKey == "asagao" and stage == "bloom" then
            if part:GetAttribute("Open") == true then
                text = "朝顔。" .. (TONE_JA[tonumber(part:GetAttribute("Tone")) or 1] or "") .. "花が開いている。"
            else
                text = "朝顔。今日の花は、もうしぼんでいる。朝顔の花は、朝のうちに開く。"
            end
        end
        -- 種を落とし終えるまでは、「種を落として」と書かない（落とす所がふさがっている間。Codex 1 巡目）
        if stage == "dry" and (CROPS[cropKey] or {}).drops and part:GetAttribute("Dropped") ~= true then
            text = (cropKey == "asagao" and "枯れた朝顔のつる。" or "枯れたひまわり。") .. "冬を越して、春には土に還る。"
        end
        -- ひまわりの頭の種を、小鳥がついばんだ様子（「こぼれた種のひまわり」の節）
        if cropKey == "sunflower" and text and fruitHooks.headText then
            text = fruitHooks.headText(part, text)
        end
        return (text or ((CROPS[cropKey] or {}).ja or "畑の株") .. "。") .. "畑（Field）を Relocate すると、一緒に動く。"
    elseif role == "Field" then
        local text = "畑。木の枠に土を入れてあって、株の育つ場所が 4 つある。"
        local growing, order = {}, {}
        for i = 1, #SLOT_X do
            local s = plantAt(i)
            if s and s:GetAttribute("CropStage") ~= "dry" then
                local ja = (CROPS[s:GetAttribute("Crop")] or {}).ja
                if ja and not growing[ja] then
                    growing[ja] = true
                    table.insert(order, ja)
                end
            end
        end
        if #order > 0 then text = text .. table.concat(order, "・") .. "が育っている。" end
        if #seedsOnField() > 0 then text = text .. "種がまいてある。" end
        return text .. "物置の種（TakeOut の Seeds・AsagaoSeeds・PumpkinSeeds）を上に置いておくと、暖かくなったころに芽を出す。"
            .. "Relocate で場所や向きを変えられる（株も一緒に動く）。"
    end
    return fruitHooks.fieldSeedText(part)
end

-- 種を Place の on で畑に置くとき: 株の無い場所の上に置く（畑の真ん中に重ならないように）。
-- 株の無い場所 → 場所と場所の間 → 手前の列、の順に、空いている所を選ぶ。
-- 返り値: 置く位置, 向き, 歩いて近づく先の外接箱 / nil（ふつうに上へ置く）
fruitHooks.fieldTarget = function(player, block, part)
    if part:GetAttribute("RenderRole") ~= "Field" or not SEED_CROP[block:GetAttribute("RenderRole")] then return nil end
    local rot = CFrame.Angles(0, yawOf(part), 0)
    local order = {}
    for i, x in ipairs(SLOT_X) do
        if not plantAt(i) then table.insert(order, { x, 0 }) end
    end
    for _, x in ipairs(BETWEEN_X) do table.insert(order, { x, 0 }) end
    for _, x in ipairs(SLOT_X) do table.insert(order, { x, FRUIT_Z[1] }) end
    for _, o in ipairs(order) do
        local pos = toWorld(part, o[1], part.Size.Y / 2 + block.Size.Y / 2, o[2])
        if not positionOccupied(player, CFrame.new(pos + Vector3.new(0, PLACE_LIFT, 0)) * rot, block) then
            -- 歩いて近づく先: 置く所の正面（畑の長い縁の外）。畑の短い向きいっぱい・置く所の幅だけの箱
            local b = { minX = math.huge, maxX = -math.huge, minY = part.Position.Y - part.Size.Y / 2, maxY = part.Position.Y + part.Size.Y / 2,
                minZ = math.huge, maxZ = -math.huge }
            for _, c in ipairs({ { -0.35, -1 }, { 0.35, -1 }, { -0.35, 1 }, { 0.35, 1 } }) do
                local q = toWorld(part, o[1] + c[1], 0, c[2] * part.Size.Z / 2)
                b.minX, b.maxX = math.min(b.minX, q.X), math.max(b.maxX, q.X)
                b.minZ, b.maxZ = math.min(b.minZ, q.Z), math.max(b.maxZ, q.Z)
            end
            return pos, rot, b
        end
    end
    return nil
end

-- 種を Place の on で畑に置いた（結果の文に、いつ芽を出すかを添える）
fruitHooks.fieldPlaced = function(block, onPart)
    if not onPart or onPart:GetAttribute("RenderRole") ~= "Field" then return nil end
    local role = block:GetAttribute("RenderRole")
    local cropKey = SEED_CROP[role]
    if not cropKey then return nil end
    return "Sown:" .. block.Name .. ":" .. role .. ":" .. sowState(cropKey, nil, block.Name)
end
fruitHooks.fieldSeedJa = function(role)
    return SEED_JA[tostring(role)] or "種"
end

-- 畑の上に載っている、持てる物（種・かぼちゃ・積み木など。手に持っている物は数えない）。
-- 畑の土に載っている物と、その上に積んである物だけ。高さでは切らない（高く積んだ木箱も、置き去りにしない。Codex 1 巡目）。
-- 載っていない物（畑の上を飛んでいる物）は数えない（Codex 2 巡目）
local function onTop(f)
    local list = {}
    local top = f.Position.Y + f.Size.Y / 2
    local cands = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part ~= f and part:GetAttribute("IsPickupObject") == true and not heldNow(part) then
            local lx, _, lz = toLocal(f, part.Position)
            local hx, hy, hz = halfExtents(part)
            -- 止まっている物だけ（畑の土すれすれを飛んでいる物を巻き込まない。Codex 3 巡目）
            if math.abs(lx) <= f.Size.X / 2 + 1.5 and math.abs(lz) <= f.Size.Z / 2 + 1.5 and part.Position.Y > top
                and (part.Anchored or part.AssemblyLinearVelocity.Magnitude < 0.5) then
                table.insert(cands, { part = part, bottom = part.Position.Y - hy, top = part.Position.Y + hy, hx = hx, hz = hz,
                    inside = math.abs(lx) <= f.Size.X / 2 + 0.1 and math.abs(lz) <= f.Size.Z / 2 + 0.1 })
            end
        end
    end
    -- 低い物から順に: 土に載っている物（真ん中が畑の上）か、もう数えた物に載っている物
    table.sort(cands, function(a, b) return a.bottom < b.bottom end)
    local kept = {}
    for _, c in ipairs(cands) do
        local rests = c.inside and c.bottom <= top + 0.2
        if not rests then
            for _, o in ipairs(kept) do
                if math.abs(c.bottom - o.top) <= 0.2
                    and math.abs(c.part.Position.X - o.part.Position.X) < c.hx + o.hx
                    and math.abs(c.part.Position.Z - o.part.Position.Z) < c.hz + o.hz then
                    rests = true
                    break
                end
            end
        end
        if rests then
            table.insert(kept, c)
            table.insert(list, c.part)
        end
    end
    return list
end

-- 模様替え（Relocate）: 畑と一緒に動く物（置き先でぶつかる物に数えない）
fruitHooks.fieldRiders = function(part)
    local list = {}
    if part:GetAttribute("RenderRole") ~= "Field" then return list end
    for s in pairs(plants) do
        if s.Parent then table.insert(list, s) end
    end
    for _, o in ipairs(onTop(part)) do table.insert(list, o) end
    return list
end

-- 模様替え（Relocate）: 畑を動かす前に呼ぶ。返した関数を、動かしたあとに呼ぶと、株と上の物が畑に付いてくる
fruitHooks.fieldCarry = function(part)
    if part:GetAttribute("RenderRole") ~= "Field" then return nil end
    local items = {}
    local yaw0 = yawOf(part)
    for _, o in ipairs(onTop(part)) do
        local lx, ly, lz = toLocal(part, o.Position)
        local rx, ry, rz = o.CFrame:ToOrientation()
        table.insert(items, { part = o, lx = lx, ly = ly, lz = lz, rx = rx, ry = ry, rz = rz })
    end
    return function()
        -- 畑が回った分だけ、上の物も縦の軸のまわりに回す（傾きは、そのまま運ぶ）
        local turned = yawOf(part) - yaw0
        for _, it in ipairs(items) do
            if it.part.Parent then
                it.part.CFrame = CFrame.new(toWorld(part, it.lx, it.ly, it.lz)) * CFrame.fromOrientation(it.rx, it.ry + turned, it.rz)
                it.part.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
                it.part.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
            end
        end
        for s in pairs(plants) do
            if s.Parent then applyStage(s) end
        end
    end
end

fruitHooks.fieldPlantName = function(name)
    name = tostring(name)
    for _, crop in pairs(CROPS) do
        if string.match(name, "^" .. crop.prefix .. "%d+$") then return true end
    end
    return false
end

-- 家の窓の文（咲いている花・付いている実・育っている株。芽は小さくて窓からは見えない。枯れた株は書かない）
fruitHooks.fieldWindow = function()
    local bloom, fruit, growing = {}, false, {}
    local function add(list, ja)
        for _, v in ipairs(list) do
            if v == ja then return end
        end
        table.insert(list, ja)
    end
    for i = 1, #SLOT_X do
        local s = plantAt(i)
        if s then
            local cropKey, stage = s:GetAttribute("Crop"), s:GetAttribute("CropStage")
            local ja = (CROPS[cropKey] or {}).ja or "株"
            if stage == "bloom" and (cropKey ~= "asagao" or s:GetAttribute("Open") == true) then
                add(bloom, ja)
            elseif stage == "flower" then
                add(bloom, ja)
            elseif stage == "fruit" or stage == "grown" then
                fruit = true
            elseif stage ~= "sprout" and stage ~= "dry" and stage ~= "seed" and stage ~= "ripe" then
                add(growing, ja)
            end
        end
    end
    -- 家の窓の文の材料（「家の窓から見える庭」の節の textHooks.fact）。静かに立っている個々の物
    -- 咲いている花・実・育っている株が同時にあれば、全部書く（並びで返す。同じ「畑では」なので、組み立てるときに続けてつながる）
    local F = textHooks.fact
    local out = {}
    if #bloom > 0 then
        local what = table.concat(bloom, "と")
        table.insert(out, F(4, "plants", "畑では", what .. "が咲いている", what .. "が咲き"))
    end
    if fruit then
        table.insert(out, F(4, "plants", "畑では", "かぼちゃの実が育っている", "かぼちゃの実が育ち"))
    end
    -- 咲いている花と同じ種類の株は、育っている株の文に重ねない（「朝顔が咲いていて、朝顔が育っている」にしない）
    local rest = {}
    for _, ja in ipairs(growing) do
        local dup = false
        for _, b in ipairs(bloom) do
            if b == ja then dup = true end
        end
        if not dup then table.insert(rest, ja) end
    end
    if #rest > 0 then
        local what = table.concat(rest, "と")
        table.insert(out, F(4, "plants", "畑では", what .. "が育っている", what .. "が育ち"))
    end
    return out
end

objectsExtra.field = {
    save = function()
        local list = {}
        for s in pairs(plants) do
            if s.Parent then
                table.insert(list, { name = s.Name, crop = s:GetAttribute("Crop"), slot = tonumber(s:GetAttribute("Slot")),
                    at = tonumber(s:GetAttribute("SproutedAt")), shift = tonumber(s:GetAttribute("CropShift")),
                    tone = tonumber(s:GetAttribute("Tone")), fruits = tonumber(s:GetAttribute("Fruits")),
                    made = tonumber(s:GetAttribute("FruitsMade")), dropped = s:GetAttribute("Dropped") == true })
            end
        end
        table.sort(list, function(a, b) return a.name < b.name end)
        local sownList = {}
        -- 前の見回りで見た場所も残す（置き直した直後に起動し直しても、次の見回りで、置いた時刻を数え直せるように。Codex 2 巡目）
        for name, at in pairs(sown) do
            local was = sownPos[name]
            -- 細かいまま残す（丸めると、0.3 ぎりぎりの置き直しを見落とす。Codex 3 巡目）
            table.insert(sownList, { name = name, at = at, lx = was and r4(was[1]) or nil, lz = was and r4(was[2]) or nil })
        end
        table.sort(sownList, function(a, b) return a.name < b.name end)
        local names = {}
        for _, n in ipairs(sprouted) do table.insert(names, n) end
        return { placed = placed, counters = { sunflower = counters.sunflower, asagao = counters.asagao, pumpkin = counters.pumpkin,
            fruit = counters.fruit }, plants = list, sown = sownList, sprouted = names }
    end,
    restore = function(v)
        -- 保存に畑の分がある: 置き場所はもう決まっている。物を放す前に、畑を地面の上へ上げる（上の種が落ちないように）。
        -- x・z・向きは、並びの戻し（extra.layout）が合わせる（どちらが先でもよい: 並びの戻しは、高さを変えない）。
        -- 空いている所が無くて、まだ出せていなかった庭（placed = false）は、地面の下のまま、もう一度探す
        if type(v) ~= "table" or v.placed ~= false then
            placed = true
            local f = fieldPart()
            if f then raise(f) end
        end
        if type(v) ~= "table" then return end
        if type(v.counters) == "table" then
            for k in pairs(counters) do
                counters[k] = math.max(counters[k], math.floor(tonumber(v.counters[k]) or 0))
            end
        end
        -- 保存庫から戻った並びは、番号が文字のこともあるので、pairs で読む
        if type(v.plants) == "table" then
            for _, item in pairs(v.plants) do
                -- 一株の失敗で、残りの株と種を落とさない
                if type(item) == "table" and type(item.name) == "string" and CROPS[item.crop]
                    and string.match(item.name, "^" .. CROPS[item.crop].prefix .. "%d+$") then
                    pcall(createPlant, item.name, item.crop, tonumber(item.slot), tonumber(item.at) or os.time(),
                        tonumber(item.shift) or 0, { tone = item.tone, fruits = item.fruits, made = item.made, dropped = item.dropped == true })
                end
            end
        end
        if type(v.sown) == "table" then
            for _, p in pairs(v.sown) do
                if type(p) == "table" and type(p.name) == "string" and tonumber(p.at) then
                    sown[p.name] = tonumber(p.at)
                    if tonumber(p.lx) and tonumber(p.lz) then sownPos[p.name] = { tonumber(p.lx), tonumber(p.lz) } end
                end
            end
        end
        if type(v.sprouted) == "table" then
            local list = {}
            for k, n in pairs(v.sprouted) do
                if tonumber(k) and type(n) == "string" then table.insert(list, { tonumber(k), n }) end
            end
            table.sort(list, function(a, b) return a[1] < b[1] end)
            for _, e in ipairs(list) do
                if #sprouted < 8 then table.insert(sprouted, e[2]) end
            end
        end
    end,
}

-- 確かめ用（DebugFruit から呼ぶ）
fruitHooks.fieldDebug = function(d)
    if d.fieldOpen ~= nil then
        if d.fieldOpen == true or d.fieldOpen == false then debugOpen = d.fieldOpen else debugOpen = nil end
    end
    if tonumber(d.sowAge) then
        -- 畑の上にあるのを、いま見てから、さかのぼらせる
        for _, e in ipairs(seedsOnField()) do
            sown[e.part.Name] = (sown[e.part.Name] or os.time()) - tonumber(d.sowAge) * 86400
        end
    end
    if tonumber(d.cropAge) then
        for s in pairs(plants) do
            if s.Parent then
                s:SetAttribute("SproutedAt", (tonumber(s:GetAttribute("SproutedAt")) or os.time()) - tonumber(d.cropAge) * 86400)
            end
        end
    end
    tick()
end

task.spawn(function()
    -- 置き場所を戻し終えてから始める
    while not objectsLoaded do
        task.wait(1)
    end
    local said = false
    while true do
        -- 畑を地面の上に出す（出せるまで、見回りのたびに試す。出るまでは、見回りは何もしない）
        if not ready then pcall(settle) end
        local ok, err = pcall(tick)
        if not ok and not said then
            said = true
            textHooks.problem("FieldError", tostring(err))
        end
        task.wait(30)
    end
end)
end)()

--------------------------------------------------------------------------------
-- 庭園灯（Lamp_1。2026-12-25 カノン「夜が暗すぎるんだけど、ライトを置こうかなぁ」）
--------------------------------------------------------------------------------
-- 池とベンチのあたりに 1 本。暗くなると自分で灯る（灯すのは renderer の NIGHT_LAMPS。空の明るさから決まるので、消し忘れも灯し忘れも無い）。
-- 当たり判定は石の台の太さの柱。腕とランタンは renderer が +X の側へ描く。模様替え（Relocate）で動かせる。
-- 起動したときは地面の下で待ち、柚月の物が全部戻ってから、場所の記録があればそこへ、無ければ空いている所に立てる
-- （先に立つと、戻ってきた雪玉や積み木を柱が押しのけるため。畑と同じ形）。
;(function()
local HOME = { 3.0, -12.1, -0.95 } -- 初めの場所と向き。家を出た瞬間の絵の真ん中あたり
local SIZE = Vector3.new(0.8, 5.5, 0.8)
local PARK_Y = -60
local placed = false
local kept = nil -- 前の起動で立っていた所 { x, z, yaw }。立てるまで持っておく（立つ前の保存で忘れないように）

local lamp = placeStatic("Lamp_1", SIZE, Vector3.new(HOME[1], PARK_Y, HOME[2]), "GardenLamp", Color3.fromRGB(107, 76, 54))
lamp:SetAttribute("Absent", true) -- 地面の下にある間は、見回しの一覧に出さない

local function stand(x, z, yaw)
    lamp.CFrame = CFrame.new(x, SIZE.Y / 2, z) * CFrame.Angles(0, yaw, 0)
    lamp:SetAttribute("Absent", nil)
    placed = true
    snowHooks.settleStill(lamp)
end

-- 灯っているか（絵の光は太陽の高さ 2 度から灯り始める）。空が分からないうちは nil
snowHooks.lampLit = function(sky)
    if not sky or tonumber(sky.SunAltitude) == nil then return nil end
    return sky.DayPhase == "night" or sky.SunAltitude <= 1
end

-- 腕の先のランタンが場所をとる箱（柱の CFrame から）
snowHooks.lampArm = function(cf)
    return CFrame.new(cf.Position.X, 4.9, cf.Position.Z) * CFrame.Angles(0, atan2Yaw(-cf.LookVector.X, -cf.LookVector.Z), 0) * CFrame.new(0.7, 0, 0),
        Vector3.new(1.4, 1.6, 0.9)
end

local STILL = { Pond = true, PathStone = true, Sunflower = true, YuzuSprout = true, FieldPlant = true }
local function free(x, z, yaw, exact)
    local params = OverlapParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { lamp, findWorkspaceChild("Lawn"), findWorkspaceChild("Meadow") }
    local cf = CFrame.new(x, SIZE.Y / 2, z) * CFrame.Angles(0, yaw, 0)
    local function clear(at, size)
        for _, hit in ipairs(Workspace:GetPartBoundsInBox(at, size, params)) do
            if hit:IsA("BasePart") and (hit.CanCollide or isCharacterPart(hit) or STILL[hit:GetAttribute("RenderRole")]) then return false end
        end
        return true
    end
    -- 前に立っていた所は、柱そのものに重なる物が無ければよい（柚月が根もとに置いた物は、そのままでよい）
    if exact then return clear(cf, SIZE - Vector3.new(0.02, 0.02, 0.02)) end
    return clear(cf, SIZE + Vector3.new(0.4, 0.2, 0.4)) and clear(snowHooks.lampArm(cf))
end

-- 前に立っていた所（初めてなら HOME）に立てる。物が重なっていれば、柚月の物を優先して、近い順に空いている所を探す
-- （物と雪玉は別々に保存されるので、間で庭が止まると、前の場所に雪玉が戻っていることがある。Codex 2 巡目）。
-- 無ければ立てない（次の見回りで、もう一度探す）
local function settle()
    if next(placingBlocks) ~= nil then return end -- 置いている途中の物がある間は、場所を決めない
    local want = kept or HOME
    local x, z = nil, nil
    if free(want[1], want[2], want[3], kept ~= nil) then
        x, z = want[1], want[2]
    else
        local cands = {}
        local function add(cx, cz)
            table.insert(cands, { cx, cz, (cx - want[1]) ^ 2 + (cz - want[2]) ^ 2 })
        end
        for cx = -17, 17 do
            for cz = -21, 5 do add(cx, cz) end
        end
        if kept then -- 柚月が決めた場所のすぐ近くを、柵の外でも先に見る（Relocate で置ける範囲の中）
            for dx = -6, 6 do
                for dz = -6, 6 do
                    if math.abs(want[1] + dx) <= 42 and math.abs(want[2] + dz) <= 42 then add(want[1] + dx, want[2] + dz) end
                end
            end
        end
        table.sort(cands, function(a, b)
            if a[3] ~= b[3] then return a[3] < b[3] end
            if a[1] ~= b[1] then return a[1] < b[1] end
            return a[2] < b[2]
        end)
        for _, c in ipairs(cands) do
            if free(c[1], c[2], want[3], false) then
                x, z = c[1], c[2]
                break
            end
        end
    end
    if not x then return end
    stand(x, z, want[3])
end

objectsExtra.lamp = {
    save = function()
        if not placed then
            if kept then return { placed = true, x = kept[1], z = kept[2], yaw = kept[3] } end
            return { placed = false }
        end
        return { placed = true, x = r4(lamp.Position.X), z = r4(lamp.Position.Z), yaw = r4(yawOf(lamp)) }
    end,
    restore = function(v)
        if type(v) == "table" and v.placed == true and tonumber(v.x) and tonumber(v.z) then
            kept = { tonumber(v.x), tonumber(v.z), tonumber(v.yaw) or HOME[3] }
        end
    end,
}

task.spawn(function()
    while not (objectsLoaded and snowLoaded) do
        task.wait(1)
    end
    task.wait(2) -- 戻ってきた雪玉が落ち着くまで
    -- 並びを戻しきれなかった起動では、どこに物があったか分からないので立てない
    while not placed and not objectsBroken do
        local ok, err = pcall(settle)
        if not ok then
            textHooks.problem("LampError", tostring(err))
            return
        end
        if not placed then task.wait(next(placingBlocks) ~= nil and 2 or 30) end
    end
end)
end)()


--------------------------------------------------------------------------------
-- 冬の庭: 雪の足あと・軒のつらら・アイスキャンドル（2026-11-12 カノン「足跡つける・キャンドルやる・つららいいね」）
--------------------------------------------------------------------------------
-- 柚月が庭へ通った理由は「自分が置いた物が、留守の間に本物の天気で変わっていること」だった（雪だるまが痩せたり太ったり）。
-- 同じ形の物を足す。どれも、雪玉が溶けるのと同じ天気の記録（weather_log）・同じ時刻の区切りで進む
-- （雪の節の流れが snowHooks.winterStep を呼ぶ。庭が止まっていた間の分も、記録がある分だけ追いつく。記録の無い間は凍らせたまま）。
--
-- 足あと（Tracks_N）: 積雪があるとき、芝生と野原を歩いた跡が残る。新しい雪が積もるほど薄れて消え、雪が無くなれば消える。
--   柚月が庭にいない夜明け前や朝に、動物の通った跡が残ることがある（日付から決まる。動物の名前は書かず、跡の形と通った所だけを書く）。
-- つらら（Icicles_East / Icicles_West）: 屋根に雪があって冷え込む日に、家の軒で少しずつ伸び、暖かい日に縮む。
--   Pickup で一本折って持てる（Icicle_N。投げると当たって砕ける）。
-- アイスキャンドル: 物置のバケツ（Bucket_N）に池の水を汲み（Scoop）、外に置くと、氷点下の時間に応じて外側から凍る。
--   殻ができたら Unmold で型から出す（IceLantern_N）。ろうそく（Candle_N）を中に置くと灯る（Light でも灯せる）。暖かい日に溶ける。
-- バケツの雨水（2026-11-22 カノン「うん」。「置いておくと、天気と季節が仕上げる」の二つ目）: 外に置いた空のバケツに、雨の間、雨水がたまる。
--   いっぱいになったら、池で汲んだ水と同じ（Water。冬に凍れば、同じように氷の殻になる）。たまりきる前の雨水は、晴れた暖かい日に少しずつ減る。
--   いっぱいになった水・汲んだ水は減らない。たまる速さ・減る速さは、柚月への説明には書かない。
-- 回数・期限・世話の義務は作らない: 何もしなくても失う物は無い（ろうそくは減らない・凍ったバケツは凍ったまま待つ・溶けた殻のろうそくは庭に残る）。
-- 伸びる速さ・凍るのに要る冷え込み・動物の来る決まりは、柚月への説明には書かない（garden_inputs.md にだけ書く）。
;(function()
local iceObjects = {} -- part -> "Bucket" | "Candle" | "IceLantern" | "Icicle"
local bucketCold = {} -- 水の入ったバケツ -> 冷え込みの足し上げ（度×時間）
local bucketRain = {} -- まだいっぱいでないバケツ -> たまった雨水（0〜1。1 でいっぱい＝Water）
-- 雨水: per は 1 時間にたまる量（天気の記録の key ごと。雨で 7 時間ほど・強い雨と雷雨で 2 時間あまりでいっぱい）。
-- dry は、晴れた暖かい日に 1 時間で減る量（20 度のとき）。little・half は、説明と絵が替わる境目
local RAIN = { per = { rain = 0.14, heavy_rain = 0.45, thunder = 0.45, sleet = 0.07 }, dry = 0.012, little = 0.15, half = 0.6 }
local litAt = {} -- ろうそく・アイスキャンドル -> 火を灯した時刻
local icicleFlying = {} -- 投げたつらら -> 投げた時刻

local COLD_THIN = 4 -- 薄い氷が張る
local COLD_SHELL = 30 -- 外側が殻になる（-5度で7時間ほど・-2.5度で15時間ほど）
local COLD_MAX = 60
local CANDLE_BURN_SECONDS = 8 * 3600
local LANTERN_START = 0.9
local LANTERN_MIN = 0.4
local ICICLE_MIN = 0.15
local ICICLE_PICK_MIN = 0.3
local ICICLE_MAX = 1.5
local ROW_SLOTS = 14
local ROW_LEN = 10.4 * HOUSE.K
local REACH = PICKUP_RANGE

local function hashText(text)
    local h = 7
    for i = 1, #text do
        h = (h * 31 + string.byte(text, i)) % 2147483647
    end
    return h
end

-- 名前（日付など）から決まる乱数
local function prng(seedText)
    local s = hashText(seedText) % 2147483646 + 1
    for _ = 1, 3 do s = (s * 16807) % 2147483647 end
    return function()
        s = (s * 16807) % 2147483647
        return s / 2147483647
    end
end

local function nextName(prefix)
    local n = 0
    for _, child in ipairs(Workspace:GetChildren()) do
        local k = tonumber(string.match(child.Name, "^" .. prefix .. "(%d+)$"))
        if k and k > n then n = k end
    end
    return prefix .. (n + 1)
end

local function isHeld(part)
    for _, hb in pairs(heldBlocksByPlayer) do
        if hb == part then return true end
    end
    return false
end

local function setAttr(part, key, value)
    if part:GetAttribute(key) ~= value then
        part:SetAttribute(key, value)
    end
end

----------------------------------------------------------------------------
-- バケツ・ろうそく・氷の殻・折ったつらら
----------------------------------------------------------------------------
-- 口が上を向いているか（倒れたバケツ・伏せたバケツには、雨水がたまらない）
local function bucketUpright(b)
    local l, r = b.CFrame.LookVector, b.CFrame.RightVector
    return l.X * r.Z - l.Z * r.X > 0.7 -- 上向きの軸の高さ（右の軸と前の軸から）
end

-- empty 空・little 雨水が少し・half 雨水が半分ほど・water 水が入っている・thin 薄い氷・shell 氷の殻
local function bucketStage(b)
    if b:GetAttribute("Water") ~= true then
        local level = bucketRain[b] or 0
        if level >= RAIN.half then return "half" end
        if level >= RAIN.little then return "little" end
        return "empty"
    end
    local c = bucketCold[b] or 0
    if c >= COLD_SHELL then return "shell" end
    if c >= COLD_THIN then return "thin" end
    return "water"
end

local function isLit(part)
    return part:GetAttribute("Lit") == true
end

local function describeIce(part)
    local kind = iceObjects[part]
    if kind == "Bucket" then
        local stage = bucketStage(part)
        setAttr(part, "Ice", stage)
        if stage == "empty" then
            return "ブリキのバケツ。持って Scoop を送ると、池の水を汲める。持てる・置ける。"
        elseif stage == "little" then
            return "ブリキのバケツ。底に、雨水が少したまっている。持って Scoop を送ると、池の水を汲める。持てる・置ける。"
        elseif stage == "half" then
            return "ブリキのバケツ。雨水が、半分ほどたまっている。持って Scoop を送ると、池の水を汲める。持てる・置ける。"
        elseif stage == "water" then
            if part:GetAttribute("FromRain") == true then
                return "雨水でいっぱいになったバケツ。外に置いておくと、冷え込んだときに外側から凍っていく。"
            end
            return "水の入ったバケツ。外に置いておくと、冷え込んだときに外側から凍っていく。"
        elseif stage == "thin" then
            return "水の入ったバケツ。表面に薄い氷が張っている。"
        end
        return "水の入ったバケツ。外側が凍って、氷の殻ができている。Unmold で型から出せる。"
    elseif kind == "Candle" then
        if isLit(part) then return "火の灯ったろうそく。持てる・置ける。" end
        return "ろうそく。Light で火を灯せる。氷の殻（IceLantern）の上に Place の on で置くと、中に入って灯る。"
    elseif kind == "IceLantern" then
        if part:GetAttribute("HasCandle") == true then
            if isLit(part) then return "アイスキャンドル。氷の殻の中で、ろうそくの火が灯っている。暖かい日には少しずつ溶ける。" end
            return "アイスキャンドル。中のろうそくの火は消えている。Light でまた灯せる。暖かい日には少しずつ溶ける。"
        end
        return "氷の殻（バケツの形に凍った氷）。中が空いていて、ろうそくを Place の on で置くと中に入って灯る。暖かい日には少しずつ溶ける。"
    elseif kind == "Icicle" then
        return "軒から折ったつらら。持てる・置ける・投げられる（当たると砕ける）。暖かい日には溶ける。"
    end
    return nil
end

local function refreshIce(part)
    if not part.Parent then return end
    local text = describeIce(part)
    if text then setAttr(part, "Description", text) end
end

local function createBucket(name, pos)
    local b = Instance.new("Part")
    b.Name = name
    b.Size = Vector3.new(0.8, 0.8, 0.8)
    b.Position = pos
    b.Anchored = false
    b.Material = Enum.Material.SmoothPlastic
    b.Color = Color3.fromRGB(176, 188, 200)
    b.CustomPhysicalProperties = PhysicalProperties.new(1.2, 0.9, 0.02, 1.0, 1.0)
    setPickupMetadata(b, "Tin", "Bucket")
    b:SetAttribute("Water", false)
    b.Parent = Workspace
    trackedBlocks[b] = true
    iceObjects[b] = "Bucket"
    refreshIce(b)
    return b
end

local function createCandle(name, pos)
    local c = Instance.new("Part")
    c.Name = name
    c.Size = Vector3.new(0.3, 0.6, 0.3)
    c.Position = pos
    c.Anchored = false
    c.Material = Enum.Material.SmoothPlastic
    c.Color = Color3.fromRGB(250, 240, 214)
    c.CustomPhysicalProperties = PhysicalProperties.new(1.5, 0.9, 0.02, 1.0, 1.0)
    setPickupMetadata(c, "Cream", "Candle")
    c:SetAttribute("Lit", false)
    c.Parent = Workspace
    trackedBlocks[c] = true
    iceObjects[c] = "Candle"
    refreshIce(c)
    return c
end

local function createLantern(name, pos, d)
    local l = Instance.new("Part")
    l.Name = name
    l.Size = Vector3.new(d, d, d)
    l.Position = pos
    l.Anchored = false
    l.Material = Enum.Material.SmoothPlastic
    l.Color = Color3.fromRGB(214, 234, 248)
    l.CustomPhysicalProperties = PhysicalProperties.new(0.9, 0.9, 0.02, 1.0, 1.0)
    setPickupMetadata(l, "Ice", "IceLantern")
    l:SetAttribute("HasCandle", false)
    l:SetAttribute("Lit", false)
    l.Parent = Workspace
    trackedBlocks[l] = true
    iceObjects[l] = "IceLantern"
    refreshIce(l)
    return l
end

local function removeIce(part)
    iceObjects[part] = nil
    bucketCold[part] = nil
    litAt[part] = nil
    icicleFlying[part] = nil
    destroyBlock(part)
end

local function createIcicle(name, pos, len)
    local p = Instance.new("Part")
    p.Name = name
    p.Size = Vector3.new(0.2, len, 0.2)
    p.Position = pos
    p.Anchored = false
    p.Material = Enum.Material.SmoothPlastic
    p.Color = Color3.fromRGB(220, 239, 255)
    p.CustomPhysicalProperties = PhysicalProperties.new(0.9, 0.9, 0.0, 1.0, 1.0)
    setPickupMetadata(p, "Ice", "Icicle")
    p.Parent = Workspace
    trackedBlocks[p] = true
    iceObjects[p] = "Icicle"
    -- 投げたつららは、何かに当たると砕けて消える（雪玉と同じ。勢いが相手に伝わるよう、少しだけ待つ）
    p.Touched:Connect(function(other)
        local at = icicleFlying[p]
        if not at or os.clock() - at < 0.05 then return end
        if not other or isCharacterPart(other) then return end
        icicleFlying[p] = nil
        task.delay(0.25, function()
            if p.Parent then removeIce(p) end
        end)
    end)
    refreshIce(p)
    return p
end

snowHooks.createBucket = createBucket
snowHooks.createCandle = createCandle

-- 火を灯す・消す
local function setLit(part, on, at)
    part:SetAttribute("Lit", on and true or false)
    litAt[part] = on and (at or os.time()) or nil
    refreshIce(part)
end

-- 灯してから時間のたった火は消える（ろうそくは減らない。Light でまた灯せる）
local function burnOut(now)
    for part, at in pairs(litAt) do
        if not part.Parent then
            litAt[part] = nil
        elseif now - at >= CANDLE_BURN_SECONDS then
            setLit(part, false)
        end
    end
end

-- 氷の殻が溶けきったら、中のろうそくは庭に残す
local function vanishLantern(l)
    local had = l:GetAttribute("HasCandle") == true
    local pos = l.Position
    removeIce(l)
    if had then
        createCandle(nextName("Candle_"), Vector3.new(pos.X, pos.Y + 0.1, pos.Z))
    end
end

-- 氷を loss（直径が減る量）だけ溶かす
local function meltIce(loss)
    if loss <= 0 then return end
    local list = {}
    for part, kind in pairs(iceObjects) do
        if kind == "IceLantern" or kind == "Icicle" then table.insert(list, part) end
    end
    for _, part in ipairs(list) do
        if part.Parent then
            local held = isHeld(part)
            if iceObjects[part] == "IceLantern" then
                local d = part.Size.X - loss
                if d < LANTERN_MIN then
                    vanishLantern(part)
                else
                    part.Size = Vector3.new(d, d, d)
                    if not held and not part.Anchored then
                        part.Position = part.Position - Vector3.new(0, loss / 2, 0)
                    end
                end
            else
                local len = part.Size.Y - loss * 2
                if len < ICICLE_MIN then
                    removeIce(part)
                else
                    part.Size = Vector3.new(0.2, len, 0.2)
                end
            end
        end
    end
end

-- 氷が1日に溶ける量。0度を超えると溶け、日が当たる間も少し溶ける（氷点下3度より暖かいときだけ）。
-- 雪玉と違い、地面に雪が無くても、氷点下なら溶けない
local function iceMeltPerDay(rec, t)
    local temp = tonumber(rec.temp_c)
    if not temp then return 0 end
    local rate = 0
    if temp > 0 then rate = rate + 0.06 * temp end
    local sunAlt = skyBodies(t)
    if sunAlt > 0 and (rec.sunny == true or rec.key == "clear") and temp > -3 then
        rate = rate + 0.04
    end
    return rate
end

----------------------------------------------------------------------------
-- 軒のつらら
----------------------------------------------------------------------------
local rows = {} -- "East" / "West" -> { part, sign, len = {...}, ja }

local function slotFactor(side, i)
    return 0.55 + prng("icicle:" .. side .. ":" .. i)() * 0.45
end

local function refreshRow(row)
    local longest, parts = 0, {}
    for i = 1, ROW_SLOTS do
        local v = row.len[i] or 0
        if v > longest then longest = v end
        parts[i] = string.format("%.2f", v)
    end
    setAttr(row.part, "Lengths", table.concat(parts, ","))
    setAttr(row.part, "Longest", round(longest, 2))
    setAttr(row.part, "Absent", longest < ICICLE_MIN)
    local text
    if longest < ICICLE_MIN then
        text = "家の" .. row.ja .. "側の軒。"
    elseif longest < ICICLE_PICK_MIN then
        text = "家の" .. row.ja .. "側の軒に下がった、小さなつらら。"
    else
        text = "家の" .. row.ja .. "側の軒に下がったつらら。いちばん長いもので " .. string.format("%.1f", longest)
            .. " ほど。Pickup で一本折って手に持てる。"
    end
    setAttr(row.part, "Description", text)
end

local function makeRow(side, sign)
    local house = findWorkspaceChild("House")
    local hx = house and house.Position.X or 0
    local hz = house and house.Position.Z or HOUSE.z
    local part = findWorkspaceChild("Icicles_" .. side) or Instance.new("Part")
    part.Name = "Icicles_" .. side
    part.Size = Vector3.new(0.3, ICICLE_MAX, ROW_LEN)
    -- 軒先（もとの寸法で、家の真ん中から 5.35・瓦の上面 5.28）のすぐ外、瓦の下の縁から下がる
    part.Position = Vector3.new(hx + sign * 5.4 * HOUSE.K, 5.2 * HOUSE.K - ICICLE_MAX / 2, hz)
    part.Anchored = true
    part.CanCollide = false
    part.CanQuery = false
    part.CanTouch = false
    part:SetAttribute("RenderRole", "Icicles")
    part.Parent = Workspace
    local len = {}
    for i = 1, ROW_SLOTS do len[i] = 0 end
    rows[side] = { part = part, sign = sign, len = len, side = side, ja = sign < 0 and "東" or "西" }
    refreshRow(rows[side])
end
makeRow("East", -1) -- 東は x の小さい方
makeRow("West", 1)

-- つららが1日に伸びる量: 屋根に雪があり、氷点下〜0度すれすれのとき。-3度あたりでよく伸び、日が差すとさらに伸びる
local function icicleGrowPerDay(rec, t)
    local temp = tonumber(rec.temp_c)
    local depth = tonumber(rec.snow_depth_cm) or 0
    if not temp or depth < 1 or temp > 0.5 or temp < -14 then return 0 end
    local f
    if temp >= -3 then
        f = 1 - (temp + 3) / 3.5 * 0.7
    else
        f = 1 - (-3 - temp) / 11 * 0.7
    end
    local g = 0.35 * f
    local sunAlt = skyBodies(t)
    if sunAlt > 0 and (rec.sunny == true or rec.key == "clear") then g = g * 1.6 end
    return g
end

local function icicleMeltPerDay(rec)
    local temp = tonumber(rec.temp_c)
    local depth = tonumber(rec.snow_depth_cm) or 0
    if not temp then return 0 end
    local m = 0
    if temp > 1 then m = m + 0.25 * (temp - 1) end
    if depth < 1 and temp > 0 then m = m + 0.4 end
    return m
end

-- 軒のつららを一本折って持つ（Pickup の name が Icicles_East / Icicles_West のとき）。扱ったら true
local function pickIcicle(player, inputData, walked)
    local name = type(inputData) == "table" and inputData.name or nil
    local row = nil
    for _, r in pairs(rows) do
        if r.part.Name == name then row = r end
    end
    if not row then return false end
    if heldBlocksByPlayer[player] then
        setResult(player, "PickupFailed:AlreadyHolding")
        return true
    end
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        setResult(player, "PickupFailed:NoBody")
        return true
    end
    local z0 = row.part.Position.Z - ROW_LEN / 2
    local step = ROW_LEN / ROW_SLOTS
    -- 折れる長さのうち、体からいちばん近い一本
    local best, bestD = nil, math.huge
    for i = 1, ROW_SLOTS do
        if (row.len[i] or 0) >= ICICLE_PICK_MIN then
            local d = math.abs(hrp.Position.Z - (z0 + (i - 0.5) * step))
            if d < bestD then best, bestD = i, d end
        end
    end
    if not best then
        setResult(player, "PickupFailed:NoIcicle:" .. row.part.Name)
        return true
    end
    local sz = z0 + (best - 0.5) * step
    local stand = Vector3.new(row.part.Position.X + row.sign * 0.95, hrp.Position.Y, sz)
    local away = math.sqrt((hrp.Position.X - stand.X) ^ 2 + (hrp.Position.Z - stand.Z) ^ 2)
    if away > 1.8 then
        if walked then
            setResult(player, "PickupFailed:OutOfRange")
            return true
        end
        walkThen(player, "Pickup", stand, function() pickIcicle(player, inputData, true) end)
        return true
    end
    local piece = createIcicle(nextName("Icicle_"), hrp.Position + HOLD_OFFSET, row.len[best])
    row.len[best] = 0
    refreshRow(row)
    heldBlocksByPlayer[player] = piece
    piece.CanCollide = false
    setPlayerBlockState(player, piece)
    setResult(player, "PickupSuccess:Icicle:" .. piece.Name)
    return true
end
snowHooks.pickIcicle = function(player, inputData)
    return pickIcicle(player, inputData, false)
end

----------------------------------------------------------------------------
-- 水を汲む・型から出す・火を灯す
----------------------------------------------------------------------------
local function scoop(player, inputData, walked)
    local held = heldBlocksByPlayer[player]
    if not held or iceObjects[held] ~= "Bucket" then
        setResult(player, "ScoopFailed:NoBucket")
        return
    end
    if held:GetAttribute("Water") == true then
        setResult(player, "ScoopFailed:Full:" .. held.Name .. ":" .. bucketStage(held))
        return
    end
    local pond = findWorkspaceChild("Pond")
    if not pond then
        setResult(player, "ScoopFailed:NoPond")
        return
    end
    local hx, _, hz = halfExtents(pond)
    if not canReach(player, pond.Position, math.max(hx, hz) + 3) then
        if walked then
            setResult(player, "ScoopFailed:OutOfRange")
            return
        end
        walkThen(player, "Scoop", approachGoal(player, { pond }, 0.5), function()
            scoop(player, inputData, true)
        end)
        return
    end
    held:SetAttribute("Water", true)
    bucketCold[held] = 0
    bucketRain[held] = nil -- たまっていた雨水に、池の水を足していっぱいにした
    setAttr(held, "FromRain", false)
    refreshIce(held)
    setResult(player, "ScoopDone:" .. held.Name)
end

-- 体の前の地面（物があればその上）の位置
local function groundAhead(player, dist)
    local hrp = getHumanoidRootPart(player)
    local look = hrp.CFrame.LookVector
    local flat = Vector3.new(look.X, 0, look.Z)
    if flat.Magnitude < 0.01 then flat = Vector3.new(0, 0, -1) else flat = flat.Unit end
    local p = hrp.Position + flat * dist
    local params = RaycastParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { player.Character, heldBlocksByPlayer[player] }
    local hit = Workspace:Raycast(Vector3.new(p.X, hrp.Position.Y + 1, p.Z), Vector3.new(0, -(FEET_OFFSET + 6), 0), params)
    local y = hit and hit.Position.Y or (hrp.Position.Y - FEET_OFFSET)
    return Vector3.new(p.X, y, p.Z)
end

local function nearestOf(player, pick)
    local hrp = getHumanoidRootPart(player)
    local best, bestD = nil, math.huge
    for part, kind in pairs(iceObjects) do
        if part.Parent and pick(part, kind) then
            local d = hrp and (part.Position - hrp.Position).Magnitude or 0
            if d < bestD then best, bestD = part, d end
        end
    end
    return best
end

local function unmold(player, inputData, walked)
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        setResult(player, "UnmoldFailed:NoBody")
        return
    end
    local held = heldBlocksByPlayer[player]
    local bucket
    if type(inputData) == "table" and inputData.name ~= nil then
        bucket = findNamed(inputData.name)
        if not bucket then
            setResult(player, "UnmoldFailed:NoSuchName:" .. tostring(inputData.name))
            return
        end
        if iceObjects[bucket] ~= "Bucket" then
            setResult(player, "UnmoldFailed:NotBucket:" .. bucket.Name)
            return
        end
    elseif held and iceObjects[held] == "Bucket" then
        bucket = held
    else
        -- 名前が無ければ: 殻のできたバケツ → 水の入ったバケツ → ほかのバケツ、の順で近いもの
        bucket = nearestOf(player, function(p, k) return k == "Bucket" and bucketStage(p) == "shell" end)
            or nearestOf(player, function(p, k) return k == "Bucket" and p:GetAttribute("Water") == true end)
            or nearestOf(player, function(p, k) return k == "Bucket" end)
        if not bucket then
            setResult(player, "UnmoldFailed:NoBucket")
            return
        end
    end
    local stage = bucketStage(bucket)
    if stage == "empty" then
        setResult(player, "UnmoldFailed:Empty:" .. bucket.Name)
        return
    end
    if stage == "little" or stage == "half" then
        setResult(player, "UnmoldFailed:Rain:" .. bucket.Name)
        return
    end
    if stage ~= "shell" then
        setResult(player, "UnmoldFailed:NotFrozen:" .. bucket.Name .. ":" .. stage)
        return
    end
    if held and held ~= bucket then
        setResult(player, "UnmoldFailed:Holding:" .. held.Name)
        return
    end
    local lanternPos
    if held == bucket then
        local g = groundAhead(player, PATH_BODY_RADIUS + 0.9)
        lanternPos = Vector3.new(g.X, g.Y + LANTERN_START / 2 + 0.03, g.Z)
    else
        if not canReach(player, bucket.Position, REACH) then
            if walked then
                setResult(player, "UnmoldFailed:OutOfRange:" .. bucket.Name)
                return
            end
            walkThen(player, "Unmold", approachGoal(player, { bucket }, 0.5), function()
                unmold(player, inputData, true)
            end)
            return
        end
        local bp = bucket.Position
        lanternPos = Vector3.new(bp.X, bp.Y - bucket.Size.Y / 2 + LANTERN_START / 2 + 0.03, bp.Z)
        -- 空になったバケツは手に持つ
        heldBlocksByPlayer[player] = bucket
        bucket.Anchored = false
        bucket.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
        bucket.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
        bucket.CanCollide = false
        bucket.Position = hrp.Position + HOLD_OFFSET
        setPlayerBlockState(player, bucket)
    end
    bucket:SetAttribute("Water", false)
    bucketCold[bucket] = nil
    bucketRain[bucket] = nil
    setAttr(bucket, "FromRain", false)
    refreshIce(bucket)
    local lantern = createLantern(nextName("IceLantern_"), lanternPos, LANTERN_START)
    setResult(player, "UnmoldDone:" .. lantern.Name .. ":" .. bucket.Name)
end

local function lightable(part, kind)
    return kind == "Candle" or (kind == "IceLantern" and part:GetAttribute("HasCandle") == true)
end

local function light(player, inputData, walked)
    local hrp = getHumanoidRootPart(player)
    if not hrp then
        setResult(player, "LightFailed:NoBody")
        return
    end
    local target
    if type(inputData) == "table" and inputData.name ~= nil then
        target = findNamed(inputData.name)
        if not target then
            setResult(player, "LightFailed:NoSuchName:" .. tostring(inputData.name))
            return
        end
        local kind = iceObjects[target]
        if kind == "IceLantern" and target:GetAttribute("HasCandle") ~= true then
            setResult(player, "LightFailed:NoCandle:" .. target.Name)
            return
        end
        if not lightable(target, kind) then
            setResult(player, "LightFailed:NotLightable:" .. target.Name)
            return
        end
    else
        -- 名前が無ければ: 火の消えているいちばん近いもの → 無ければ灯っているいちばん近いもの
        target = nearestOf(player, function(p, k) return lightable(p, k) and not isLit(p) end)
            or nearestOf(player, lightable)
        if not target then
            setResult(player, "LightFailed:NoTarget")
            return
        end
    end
    if not isHeld(target) and not canReach(player, target.Position, REACH) then
        if walked then
            setResult(player, "LightFailed:OutOfRange:" .. target.Name)
            return
        end
        walkThen(player, "Light", approachGoal(player, { target }, 0.5), function()
            light(player, inputData, true)
        end)
        return
    end
    if isLit(target) then
        setResult(player, "LightDone:" .. target.Name .. ":Already")
        return
    end
    setLit(target, true)
    setResult(player, "LightDone:" .. target.Name)
end

snowHooks.scoop = function(player, inputData) scoop(player, inputData, false) end
snowHooks.unmold = function(player, inputData) unmold(player, inputData, false) end
snowHooks.light = function(player, inputData) light(player, inputData, false) end

-- ろうそくを氷の殻の上に置いたら、中に入って灯る
local function lanternUnder(candle)
    for part, kind in pairs(iceObjects) do
        if kind == "IceLantern" and part.Parent and part:GetAttribute("HasCandle") ~= true then
            local dx, dz = candle.Position.X - part.Position.X, candle.Position.Z - part.Position.Z
            local gap = (candle.Position.Y - candle.Size.Y / 2) - (part.Position.Y + part.Size.Y / 2)
            if dx * dx + dz * dz < (part.Size.X * 0.5) ^ 2 and math.abs(gap) < 0.35 then
                return part
            end
        end
    end
    return nil
end

local prevAfterPlace = snowHooks.afterPlace
snowHooks.afterPlace = function(player, block)
    if prevAfterPlace then prevAfterPlace(player, block) end
    if iceObjects[block] == "Candle" and block.Parent then
        local lantern = lanternUnder(block)
        if lantern then
            removeIce(block)
            lantern:SetAttribute("HasCandle", true)
            setLit(lantern, true)
        end
    end
end
-- Place の結果の文に添える（置いた時点で分かっていること）
snowHooks.placeNote = function(block, onPart)
    if iceObjects[block] == "Candle" and onPart and iceObjects[onPart] == "IceLantern"
        and onPart:GetAttribute("HasCandle") ~= true then
        return "CandleIn:" .. onPart.Name
    end
    return nil
end

----------------------------------------------------------------------------
-- 雪の足あと
----------------------------------------------------------------------------
local tracks = {} -- 名前 -> { name, part, maker, fill, madeAt, pts = {{x, z}, ...}, note }
local MAX_OWN_TRACKS = 120
local TRACK_POINTS_MAX = 80
local TRACK_STEP = 0.6
local TRACK_JUMP = 6 -- 一度の見張り（0.1 秒）でこれより離れたら、歩いたのではなく運ばれたと見る（歩く速さは 1 秒に 16 ほど）
local SNOW_ERASE_CM = 3 -- 新しい雪がこれだけ積もると、足あとは消える
local TRACK_AGE_FADE = 0.08 -- 雪が降らなくても、1日にこれだけ薄れる（風でならされる）
local SHAPE_JA = {
    self = "雪の上の足あと。あなたが歩いた跡。",
    fox = "雪の上の足あと。小さな丸い跡が、ほぼ一直線に点々と続いている。",
    hare = "雪の上の足あと。細長い跡が二つ横に並び、その後ろに小さな跡が縦に二つ。同じ形が、間をあけて跳ぶように続いている。",
    squirrel = "雪の上の足あと。小さな四つの跡がひとかたまりになって、跳ぶように続いている。",
    bird = "雪の上の足あと。細い三本線の小さな跡が、ちょこちょこと並んでいる。",
    bear = "雪の上の足あと。あなたの足あとよりずっと大きな跡が、左右交互に、ゆったりした歩幅で続いている。幅の広い丸い跡の前に、小さな跡が五つ並んでいる。",
}

local function pointsText(pts)
    local out = {}
    for i, q in ipairs(pts) do
        out[i] = string.format("%.1f,%.1f", q[1], q[2])
    end
    return table.concat(out, ";")
end

local function refreshTrack(t)
    if not t.part.Parent then return end
    setAttr(t.part, "Points", pointsText(t.pts))
    setAttr(t.part, "Maker", t.maker)
    setAttr(t.part, "Fade", math.floor(clampValue(t.fill, 0, 1) * 4) / 4)
    local text = SHAPE_JA[t.maker] or SHAPE_JA.self
    if t.note and t.note ~= "" then text = text .. t.note end
    if t.fill >= 0.5 then text = text .. "新しい雪をかぶって、薄くなっている。" end
    setAttr(t.part, "Description", text)
end

local function removeTrack(name)
    local t = tracks[name]
    if not t then return end
    tracks[name] = nil
    if t.part.Parent then t.part:Destroy() end
end

local function addTrack(maker, pts, madeAt, fill, note, name)
    name = name or nextName("Tracks_")
    if findWorkspaceChild(name) then return nil end
    local p = Instance.new("Part")
    p.Name = name
    p.Size = Vector3.new(0.2, 0.05, 0.2)
    p.Position = Vector3.new(pts[1][1], 0.08, pts[1][2])
    p.Anchored = true
    p.CanCollide = false
    p.CanQuery = false
    p.CanTouch = false
    p:SetAttribute("RenderRole", "Tracks")
    p.Parent = Workspace
    local t = { name = name, part = p, maker = maker, fill = fill or 0, madeAt = madeAt or os.time(), pts = pts, note = note }
    tracks[name] = t
    refreshTrack(t)
    -- 自分の足あとが増えすぎたら、いちばん古いものから消す（柚月には見せない上限。古い跡は雪でほぼ消えている）
    if maker == "self" then
        local own, oldest = 0, nil
        for _, q in pairs(tracks) do
            if q.maker == "self" then
                own = own + 1
                if not oldest or q.madeAt < oldest.madeAt then oldest = q end
            end
        end
        if own > MAX_OWN_TRACKS and oldest and oldest ~= t then removeTrack(oldest.name) end
    end
    return t
end

local function clearTracks()
    local names = {}
    for name in pairs(tracks) do table.insert(names, name) end
    for _, name in ipairs(names) do removeTrack(name) end
end

-- 歩いた跡を残す（積雪があり、芝生か野原の上を歩いているとき）
local walking = {} -- player -> { name = いま伸ばしている跡 } / { first = {x, z} }
local function stepWalking()
    for _, player in ipairs(Players:GetPlayers()) do
        local hrp = getHumanoidRootPart(player)
        local ok = hrp and hrp:GetAttribute("AtHome") ~= true and skyNow ~= nil and skyNow.SnowPlay == true
            and player:GetAttribute("FeetY") == 0 and math.abs(hrp.Position.Y - FEET_OFFSET) < 0.4
        if not ok then
            walking[player] = nil
        else
            local x, z = hrp.Position.X, hrp.Position.Z
            local w = walking[player]
            local t = w and w.name and tracks[w.name] or nil
            if not t then
                local f = w and w.first
                local d = f and math.sqrt((x - f[1]) ^ 2 + (z - f[2]) ^ 2) or nil
                if not f or d > TRACK_JUMP then
                    walking[player] = { first = { x, z } }
                elseif d >= TRACK_STEP then
                    local made = addTrack("self", { f, { x, z } }, os.time(), 0, nil)
                    walking[player] = made and { name = made.name } or nil
                end
            else
                local pts = t.pts
                local last = pts[#pts]
                local d = math.sqrt((x - last[1]) ^ 2 + (z - last[2]) ^ 2)
                if d > TRACK_JUMP then
                    walking[player] = { first = { x, z } } -- 運ばれた（家の前へ出直したときなど）
                elseif d >= TRACK_STEP then
                    local merged = false
                    if #pts >= 2 then
                        -- ほぼまっすぐ続いているなら、点を増やさずに終わりの点を伸ばす
                        local a = pts[#pts - 1]
                        local ux, uz = last[1] - a[1], last[2] - a[2]
                        local vx, vz = x - last[1], z - last[2]
                        local ul, vl = math.sqrt(ux * ux + uz * uz), math.sqrt(vx * vx + vz * vz)
                        if ul > 0.01 and vl > 0.01 and ul < 14 then
                            local cross = math.abs(ux * vz - uz * vx) / (ul * vl)
                            local dot = (ux * vx + uz * vz) / (ul * vl)
                            if cross < 0.1 and dot > 0 then
                                pts[#pts] = { x, z }
                                merged = true
                            end
                        end
                    end
                    if not merged then
                        if #pts >= TRACK_POINTS_MAX then
                            walking[player] = { first = { last[1], last[2] } }
                        else
                            table.insert(pts, { x, z })
                        end
                    end
                    refreshTrack(t)
                end
            end
        end
    end
end

-- from〜to の天気の記録から、雪の増えた分・雪が無くなったことを拾う
local function snowEvents(from, to)
    local items = snowHooks.weatherLog or {}
    local events = {}
    for i, rec in ipairs(items) do
        local t0 = tonumber(rec.t)
        if t0 and t0 > from and t0 <= to then
            local d = tonumber(rec.snow_depth_cm) or 0
            local prev = items[i - 1] and tonumber(items[i - 1].snow_depth_cm) or nil
            table.insert(events, { t = t0, add = (prev and d > prev) and (d - prev) or 0, gone = d < 1 })
        end
    end
    return events
end

-- 足あと一つを from〜to の分だけ薄くする。消えるなら true
local function fadeTrack(t, from, to, events)
    local since = math.max(from, t.madeAt)
    local fill = t.fill + math.max(0, to - since) / 86400 * TRACK_AGE_FADE
    local gone = false
    for _, ev in ipairs(events) do
        if ev.t > t.madeAt then
            fill = fill + ev.add / SNOW_ERASE_CM
            if ev.gone then gone = true end
        end
    end
    t.fill = fill
    return gone or fill >= 1
end

-- 新しい雪で薄れる・雪が無くなれば消える（from〜to の天気の記録で）
local function stepTracks(from, to)
    if next(tracks) == nil then return end
    local events = snowEvents(from, to)
    local drop = {}
    for name, t in pairs(tracks) do
        if fadeTrack(t, from, to, events) then
            table.insert(drop, name)
        else
            refreshTrack(t)
        end
    end
    for _, name in ipairs(drop) do removeTrack(name) end
end

----------------------------------------------------------------------------
-- 留守の間に来る動物の足あと
----------------------------------------------------------------------------
-- 日付と動物の名前から決まる乱数で、その日に来るか・何時ごろ来るか・どこを通るかを決める。
-- 来るのは積雪があるときだけ。来る時刻に柚月が庭にいれば、その回は来ない（庭が止まっていた間の分は、来たことにする）。
-- 庭の物は動かさない・持っていかない（置いた物はそのまま、という約束を守る）。跡が残るだけ。
local VISITORS = {
    { id = "fox", p = 0.40, h0 = 1.0, h1 = 4.5 },
    { id = "hare", p = 0.35, h0 = 2.0, h1 = 5.0 },
    { id = "squirrel", p = 0.45, h0 = 6.5, h1 = 8.5 },
    { id = "bird", p = 0.50, h0 = 7.0, h1 = 9.5 },
    -- まれな訪れ（2026-11-16 カノン「年に1回しか起きないようなことが365種類必要」「足跡に限って熊の足跡があってもいいかもしれない」）。
    -- months = 来る月（書かなければ一年じゅう）。くじは動物ごとに別（seed に id が入る）なので、行を足しても、ほかの動物の予定は動かない。
    -- 熊: 冬ごもりの前と明けの、雪のある月だけ。積雪のある日は年に 90 日ほどなので、0.012 で年に 1 回ほど。
    -- 柵の中には入らない。餌台・種・柚月が置いた物とは結びつけない（柚月のした事が呼んだ、と読める形にしない）。姿は出さない。
    { id = "bear", p = 0.012, h0 = 0.5, h1 = 4.0, months = { 3, 4, 11, 12 } },
}
-- （一番外の local を増やさないよう、snowHooks に載せる。昼の動物の節も使う）
snowHooks.inMonths = function(months, month)
    if type(months) ~= "table" then return true end
    for _, m in ipairs(months) do
        if m == month then return true end
    end
    return false
end
local VISIT_CATCHUP_SECONDS = 36 * 3600
local AVOID_ROLES = { House = true, Shed = true, Bench = true, FlowerBed = true, Bush = true, Crate = true, Rock = true, Pond = true, Sign = true, Tree = true,
    FeedTable = true, GardenLamp = true }

-- 足あとが通らない箱の、物のまわりに取る余白
local function avoidMargin(role)
    return role == "House" and 1.2 or (role == "Tree" and 0.25 or 0.45)
end

-- 足あとが通らない所（家・物置・池・花壇など）の箱
local function avoidBoxes()
    local boxes = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") then
            local role = part:GetAttribute("RenderRole")
            local big = snowObjects[part] and part.Size.X > 0.9
            if AVOID_ROLES[role] or big or HOUSE.floor[part.Name] then
                local hx, _, hz = halfExtents(part)
                local m = avoidMargin(role)
                local p = part.Position
                table.insert(boxes, { x0 = p.X - hx - m, x1 = p.X + hx + m, z0 = p.Z - hz - m, z1 = p.Z + hz + m })
            end
        end
    end
    return boxes
end

local function insideBox(b, x, z)
    return x > b.x0 and x < b.x1 and z > b.z0 and z < b.z1
end

local function insideAny(boxes, x, z)
    for _, b in ipairs(boxes) do
        if insideBox(b, x, z) then return true end
    end
    return false
end

-- 線分 a→b が箱を横切るか（横切り始める所の t を返す）
local function segHitsBox(b, ax, az, bx, bz)
    local t0, t1 = 0, 1
    local dx, dz = bx - ax, bz - az
    local function clip(p, q)
        if math.abs(p) < 1e-9 then return q >= 0 end
        local r = q / p
        if p < 0 then
            if r > t1 then return false end
            if r > t0 then t0 = r end
        else
            if r < t0 then return false end
            if r < t1 then t1 = r end
        end
        return true
    end
    if clip(-dx, ax - b.x0) and clip(dx, b.x1 - ax) and clip(-dz, az - b.z0) and clip(dz, b.z1 - az) then
        if t1 - t0 > 1e-6 then return t0 end
    end
    return nil
end

-- a から b へ、箱をよけた折れ線（a は含めない）
local function routeAround(boxes, ax, az, bx, bz, depth)
    local hit, hitT = nil, math.huge
    for _, b in ipairs(boxes) do
        -- 始まりか終わりの点を中に持つ箱は、よけようがないので、この区間では見ない
        -- （見ると、回り道の角が一つも選べず、ほかの物もよけずにまっすぐ進んでしまう）
        if not insideBox(b, ax, az) and not insideBox(b, bx, bz) then
            local t = segHitsBox(b, ax, az, bx, bz)
            if t and t < hitT then hit, hitT = b, t end
        end
    end
    if not hit or depth <= 0 then
        return { { bx, bz } }
    end
    local e = 0.35
    local corners = { { hit.x0 - e, hit.z0 - e }, { hit.x1 + e, hit.z0 - e }, { hit.x1 + e, hit.z1 + e }, { hit.x0 - e, hit.z1 + e } }
    local best, bestLen = nil, math.huge
    for _, c in ipairs(corners) do
        local same = math.abs(c[1] - ax) < 0.05 and math.abs(c[2] - az) < 0.05
        if not same and not segHitsBox(hit, ax, az, c[1], c[2]) then
            local len = math.sqrt((c[1] - ax) ^ 2 + (c[2] - az) ^ 2) + math.sqrt((bx - c[1]) ^ 2 + (bz - c[2]) ^ 2)
            if len < bestLen then best, bestLen = c, len end
        end
    end
    if not best then
        return { { bx, bz } }
    end
    local out = routeAround(boxes, ax, az, best[1], best[2], depth - 1)
    for _, q in ipairs(routeAround(boxes, best[1], best[2], bx, bz, depth - 1)) do
        table.insert(out, q)
    end
    return out
end

-- 通る点の並びを、箱をよけた折れ線にする
local function routed(boxes, waypoints)
    local pts = { { waypoints[1][1], waypoints[1][2] } }
    for i = 2, #waypoints do
        local a = pts[#pts]
        for _, q in ipairs(routeAround(boxes, a[1], a[2], waypoints[i][1], waypoints[i][2], 4)) do
            local last = pts[#pts]
            local same = math.abs(q[1] - last[1]) < 0.05 and math.abs(q[2] - last[2]) < 0.05
            if not same and #pts < TRACK_POINTS_MAX then table.insert(pts, q) end
        end
    end
    return pts
end

-- 野原の外れ（南・東・西）。家の裏（北）からは来ない
local function edgePoint(r)
    local side = r()
    if side < 0.4 then
        return { -34 + r() * 68, -40 }, "南の野原"
    elseif side < 0.7 then
        return { -40, -34 + r() * 38 }, "東の野原"
    end
    return { 40, -34 + r() * 38 }, "西の野原"
end

local function freePoint(boxes, r, x0, x1, z0, z1)
    for _ = 1, 12 do
        local x, z = x0 + r() * (x1 - x0), z0 + r() * (z1 - z0)
        if not insideAny(boxes, x, z) then return { x, z } end
    end
    return nil
end

local function snowmanBase()
    local best = nil
    for ball in pairs(snowObjects) do
        if ball.Parent and ball:GetAttribute("SnowmanPart") == "base" then
            if not best or ball.Size.X > best.Size.X then best = ball end
        end
    end
    return best
end

local function partsWithRole(role, pick)
    local list = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part:GetAttribute("RenderRole") == role and (not pick or pick(part)) then
            table.insert(list, part)
        end
    end
    table.sort(list, function(a, b) return a.Name < b.Name end)
    return list
end

local function fallenYuzu()
    return partsWithRole("Yuzu", function(p)
        return p:GetAttribute("OnTree") ~= true and p.Position.Y < 1 and not isHeld(p)
    end)
end

-- 動物ごとの道。{ 点の並び, 通った所の文 } を返す（道が作れなければ nil）
local function visitorPath(id, r)
    local boxes = avoidBoxes()
    if id == "fox" then
        local s, sName = edgePoint(r)
        local e, eName = edgePoint(r)
        local man = snowmanBase()
        local way, note = { s }, nil
        if man then
            -- 雪だるまのまわりをひと回りしていく
            local c = man.Position
            local rad = man.Size.X / 2 + 1.1
            local a0 = atan2(s[2] - c.Z, s[1] - c.X)
            for k = 0, 8 do
                local a = a0 + k / 8 * math.pi * 2
                table.insert(way, { c.X + math.cos(a) * rad, c.Z + math.sin(a) * rad })
            end
            note = sName .. "から来て、雪だるまのまわりをひと回りし、" .. eName .. "へ抜けている。"
            table.insert(way, e)
            -- 雪だるまの輪はよけずにそのまま通す（輪の外の区間だけ箱をよける）
            local head = routed(boxes, { way[1], way[2] })
            for k = 3, #way - 1 do table.insert(head, way[k]) end
            for _, q in ipairs(routeAround(boxes, way[#way - 1][1], way[#way - 1][2], e[1], e[2], 4)) do
                table.insert(head, q)
            end
            return head, note
        end
        local mid = freePoint(boxes, r, -16, 16, -20, 6)
        if not mid then return nil end
        note = sName .. "から来て、芝生を横切り、" .. eName .. "へ抜けている。"
        return routed(boxes, { s, mid, e }), note
    elseif id == "hare" then
        table.insert(boxes, { x0 = -20.6, x1 = 20.6, z0 = -24.6, z1 = 10.6 }) -- 柵の中は通らない（柵の外を回る）
        local s, sName = edgePoint(r)
        local way = { s }
        for _ = 1, 3 + math.floor(r() * 2) do
            local q
            if r() < 0.5 then
                q = freePoint(boxes, r, -36, 36, -38, -27)
            else
                local sx = r() < 0.5 and -1 or 1
                q = freePoint(boxes, r, sx * 23, sx * 37, -30, 6)
            end
            if q then table.insert(way, q) end
        end
        local e, eName = edgePoint(r)
        table.insert(way, e)
        return routed(boxes, way), sName .. "から来て、柵の外の野原を行ったり来たりし、" .. eName .. "へ抜けている。"
    elseif id == "squirrel" then
        local trees = partsWithRole("Tree")
        if #trees < 2 then return nil end
        local ia = math.floor(r() * #trees) % #trees + 1
        local ib = (ia - 1 + 1 + math.floor(r() * (#trees - 1)) % (#trees - 1)) % #trees + 1
        local a, b = trees[ia], trees[ib]
        if not a or not b or a == b then return nil end
        local stops, names = { a }, { a.Name }
        -- 種の置いてある餌台があれば、途中で寄る（2026-11-14 カノン。前は落ちた柚子の実に寄っていたが、
        -- リスは酸っぱい柑橘を食べないので替えた）。寄るだけで、種には触らない（食べるのは、昼に姿を見せる動物だけ）
        local feeder = snowHooks.feeder
        local feedTable = feeder and feeder.table()
        if feedTable and feedTable ~= a and feedTable ~= b and #feeder.seeds() > 0 then
            table.insert(stops, feedTable)
            table.insert(names, feedTable.Name)
        end
        table.insert(stops, b)
        table.insert(names, b.Name)
        local way = {}
        for i, part in ipairs(stops) do
            local other = stops[i + 1] or stops[i - 1]
            local dx, dz = other.Position.X - part.Position.X, other.Position.Z - part.Position.Z
            local len = math.max(0.01, math.sqrt(dx * dx + dz * dz))
            -- 木も餌台も、足あとが通らない箱（avoidBoxes）を持つ。寄る点は、その箱のすぐ外（0.1）に取る。
            -- 箱の中に取ると、そこから出る区間で回り道の角が一つも選べず、途中の物をよけずにまっすぐ進んでしまう
            -- （2026-11-14 まで、木の根もとの点は木から 0.9 の所で、向きが斜めだと箱の中だった）
            -- すぐ隣に別の物（岩など）があって、その箱の中になるときは、向きを少しずつ回して空いている所を探す
            local hx, _, hz = halfExtents(part)
            local m = avoidMargin(part:GetAttribute("RenderRole")) + 0.1
            local base = atan2(dz, dx)
            local spot = nil
            for _, turn in ipairs({ 0, 45, -45, 90, -90, 135, -135, 180 }) do
                local ang = base + math.rad(turn)
                local ux, uz = math.cos(ang), math.sin(ang)
                local off = math.min((hx + m) / math.max(math.abs(ux), 1e-6), (hz + m) / math.max(math.abs(uz), 1e-6))
                local q = { part.Position.X + ux * off, part.Position.Z + uz * off }
                if not spot then spot = q end -- どの向きも空いていなければ、次の物へ向いた点のまま
                if not insideAny(boxes, q[1], q[2]) then
                    spot = q
                    break
                end
            end
            table.insert(way, spot)
        end
        local note
        if #names == 3 then
            note = names[1] .. " の根もとから " .. names[2] .. " のそばへ寄り、" .. names[3] .. " の根もとまで続いている。"
        else
            note = names[1] .. " の根もとから " .. names[2] .. " の根もとまで続いている。"
        end
        return routed(boxes, way), note
    elseif id == "bird" then
        local spots = {}
        for _, f in ipairs(fallenYuzu()) do table.insert(spots, f) end
        for _, n in ipairs({ "Bench_1", "Tree_3", "Tree_4", "Sign" }) do
            local q = findWorkspaceChild(n)
            if q then table.insert(spots, q) end
        end
        if #spots == 0 then return nil end
        local spot = spots[1 + math.floor(r() * #spots)]
        local a = r() * math.pi * 2
        local cx, cz = spot.Position.X + math.cos(a) * 1.8, spot.Position.Z + math.sin(a) * 1.8
        local way = {}
        for _ = 1, 9 + math.floor(r() * 4) do
            local q = freePoint(boxes, r, cx - 1.6, cx + 1.6, cz - 1.6, cz + 1.6)
            if q then table.insert(way, q) end
        end
        if #way < 3 then return nil end
        return way, spot.Name .. " のそばを、あちこち歩きまわっている。"
    elseif id == "bear" then
        -- 柵の中は通らない。柵から 3 ほど離れた所を回る（角を回るときも、柵のすぐ際は歩かない）
        table.insert(boxes, { x0 = -23.5, x1 = 23.5, z0 = -27.5, z1 = 10.6 })
        -- できた道を、もう一度ぜんぶの箱に当てて確かめる（Codex 1 巡目）。routeAround は、端の点を中に持つ箱をその区間では見ないので、
        -- 野原の物をよけた角が柵の箱の中に入ると、次の区間が柵の中を通ってしまう。回り道の深さが尽きたときも、まっすぐ結ぶ。
        -- どの区間も、どの箱（柵・物）にもかからない道だけを使う。かかったら、点を引き直す。何度引いても駄目なら、その回は来ない
        local function clear(pts)
            if #pts < 2 then return false end
            for i = 1, #pts - 1 do
                for _, b in ipairs(boxes) do
                    if insideBox(b, pts[i][1], pts[i][2]) or insideBox(b, pts[i + 1][1], pts[i + 1][2])
                        or segHitsBox(b, pts[i][1], pts[i][2], pts[i + 1][1], pts[i + 1][2]) then
                        return false
                    end
                end
            end
            return true
        end
        for _ = 1, 8 do
            local s, sName = edgePoint(r)
            local way = { s }
            local q1 = freePoint(boxes, r, -30, 30, -36, -29) -- 柵の南の野原
            local q2 = nil
            if r() < 0.5 then
                local sx = r() < 0.5 and -1 or 1
                q2 = freePoint(boxes, r, sx * 26, sx * 36, -26, 0) -- 柵の東か西の野原
            end
            -- 来た外れに近い点から先に通る（同じ道を行って戻る形を減らす）
            if q1 and q2 and (q2[1] - s[1]) ^ 2 + (q2[2] - s[2]) ^ 2 < (q1[1] - s[1]) ^ 2 + (q1[2] - s[2]) ^ 2 then
                q1, q2 = q2, q1
            end
            if q1 then table.insert(way, q1) end
            if q2 then table.insert(way, q2) end
            local e, eName = edgePoint(r)
            table.insert(way, e)
            if #way >= 3 then
                local pts = routed(boxes, way)
                -- 道の終わりが、決めた外れまで届いていること（点の数の限りで途中で切れた道は使わない）
                local last = pts[#pts]
                if clear(pts) and math.abs(last[1] - e[1]) < 0.05 and math.abs(last[2] - e[2]) < 0.05 then
                    return pts, sName .. "から来て、柵の外の野原をゆっくり横切り、" .. eName .. "へ抜けている。"
                end
            end
        end
        return nil
    end
    return nil
end

local function recordAt(t)
    local found = nil
    for _, rec in ipairs(snowHooks.weatherLog or {}) do
        local t0 = tonumber(rec.t)
        if t0 and t0 <= t and t - t0 <= 3 * 3600 then found = rec end
    end
    return found
end

local function someoneOutside()
    for _, player in ipairs(Players:GetPlayers()) do
        local hrp = getHumanoidRootPart(player)
        if hrp and hrp:GetAttribute("AtHome") ~= true then return true end
    end
    return false
end

local function visit(id, at, seed, to)
    local path, note = visitorPath(id, prng(seed .. ":path"))
    if not path or #path < 2 then return nil end
    local t = addTrack(id, path, at, 0, note)
    if t and to and to > at then
        -- 来てから今までに降った雪の分だけ、薄くしておく（追いつきのとき）
        if fadeTrack(t, at, to, snowEvents(at, to)) then
            removeTrack(t.name)
            return nil
        end
        refreshTrack(t)
    end
    return t
end

-- from〜to の間に、来る時刻を迎えた動物の足あとを残す
local function stepVisitors(from, to)
    local dayIndex = math.floor((to + JST_OFFSET) / 86400)
    for back = 2, 0, -1 do
        local dayStart = (dayIndex - back) * 86400 - JST_OFFSET
        local date = os.date("!%Y-%m-%d", dayStart + JST_OFFSET)
        for _, v in ipairs(VISITORS) do
            local seed = "visit:" .. date .. ":" .. v.id
            local r = prng(seed)
            local comes = r() < v.p
            local at = dayStart + (v.h0 + r() * (v.h1 - v.h0)) * 3600
            -- 来る月が決まっている動物は、その月だけ（くじは月に関わらず同じ数だけ引く）
            if not snowHooks.inMonths(v.months, tonumber(os.date("!%m", dayStart + JST_OFFSET))) then comes = false end
            if comes and at > from and at <= to and to - at <= VISIT_CATCHUP_SECONDS then
                local rec = recordAt(at)
                local depth = rec and tonumber(rec.snow_depth_cm) or 0
                local live = to - at < 60
                if depth >= 2.5 and not (live and someoneOutside()) then
                    local ok, err = pcall(visit, v.id, at, seed, to)
                    if not ok then textHooks.problem("VisitorError", tostring(err)) end
                end
            end
        end
    end
end

----------------------------------------------------------------------------
-- 時間を進める（雪の節の流れから、溶かすのと同じ区切りで呼ばれる）
----------------------------------------------------------------------------
local function applySpan(rec, a, b)
    local days = (b - a) / 86400
    local hours = days * 24
    local mid = (a + b) / 2
    local temp = tonumber(rec.temp_c)
    -- 落ち葉の山の湿り（「落ち葉の山」の節）。ここで落ちても、氷・つららを止めない
    if fruitHooks.leavesSpan then pcall(fruitHooks.leavesSpan, rec, hours, mid) end
    -- 地面の湿り（「空と地面に起きること」の節。水たまりと朝もや）。ここで落ちても、氷・つららを止めない
    if fruitHooks.groundSpan then pcall(fruitHooks.groundSpan, rec, hours, mid) end
    -- バケツの雨水: 雨の間、外に置いた口が上を向いたバケツにたまる。いっぱいになったら、汲んだ水と同じ（Water）。
    -- たまりきる前の雨水は、日の出ている晴れた暖かい間（10 度以上）に少しずつ減る。いっぱいになった水・汲んだ水は減らない
    local gain = RAIN.per[tostring(rec.key)]
    local dry = 0
    -- 日の高さが数で取れないときは、減らさない（ここで落ちると、同じ区切りの氷・つららまで止まる。Codex 1 巡目）
    if not gain and temp and temp >= 10 and (rec.sunny == true or rec.key == "clear") and (tonumber((skyBodies(mid))) or 0) > 0 then
        dry = RAIN.dry * clampValue((temp - 5) / 15, 0.3, 1.5)
    end
    local filled = {} -- この区切りで雨水がいっぱいになったバケツ（冷え込みは、次の区切りから数える。Codex 1 巡目）
    if gain or dry > 0 then
        for part, kind in pairs(iceObjects) do
            -- 家の中へ持って入っている間（AtHome）はたまらない・減らない。庭にあれば、手に持っていてもたまる（氷と同じ）
            if kind == "Bucket" and part.Parent and part:GetAttribute("Water") ~= true and part:GetAttribute("AtHome") ~= true then
                local level = bucketRain[part] or 0
                if gain then
                    if bucketUpright(part) then level = level + gain * hours end
                else
                    level = level - dry * hours
                end
                if level >= 1 then
                    bucketRain[part] = nil
                    part:SetAttribute("Water", true)
                    setAttr(part, "FromRain", true)
                    bucketCold[part] = 0
                    filled[part] = true
                else
                    bucketRain[part] = level > 0 and level or nil
                end
            end
        end
    end
    if temp then
        for part, kind in pairs(iceObjects) do
            -- 家の中へ持って入っている間（AtHome）は凍らない。庭にあれば、手に持っていても凍る
            if kind == "Bucket" and part.Parent and part:GetAttribute("Water") == true and part:GetAttribute("AtHome") ~= true
                and not filled[part] then
                local c = bucketCold[part] or 0
                if temp < -0.5 then
                    c = c + (-temp - 0.5) * hours
                elseif temp > 0.5 then
                    c = c - temp * 1.5 * hours
                end
                bucketCold[part] = clampValue(c, 0, COLD_MAX)
            end
        end
    end
    meltIce(iceMeltPerDay(rec, mid) * days)
    local g = icicleGrowPerDay(rec, mid) * days
    local m = icicleMeltPerDay(rec) * days
    if g > 0 or m > 0 then
        for side, row in pairs(rows) do
            for i = 1, ROW_SLOTS do
                local k = slotFactor(side, i)
                row.len[i] = clampValue((row.len[i] or 0) + g * k - m, 0, ICICLE_MAX * k)
            end
        end
    end
end

local function refreshAll()
    for part in pairs(iceObjects) do
        if part.Parent then
            refreshIce(part)
        else
            iceObjects[part] = nil
            bucketCold[part] = nil
            bucketRain[part] = nil
            litAt[part] = nil
        end
    end
    for _, row in pairs(rows) do refreshRow(row) end
end

----------------------------------------------------------------------------
-- 庭に来る動物（姿が見える。2026-11-13 カノン「そもそも庭に動物がいてもいいね。窓から見て動物がいれば外に出るかも」）
----------------------------------------------------------------------------
-- 昼間、リスや小鳥が庭に来る。足あとを残す夜の訪れ（上の節）とは別の仕組み。
-- - いつ来るかは日付から決まる（日付の乱数）。窓を見る時間帯（朝・昼すぎ・午後）にかかる訪れは 4 日に 1 回
--   （カノン指定「4日に1回くらい」）。ほかに、その時間帯を外した訪れが 3 割の日にある。雨の間は来ない。
-- - 庭の物は動かさない・持っていかない（「置いた物はそのまま」の約束）。
-- - 柚月が歩いて近づいても、離れない。その場で、こちらを見る（2026-11-17 カノン。下の greet）。
--   柚月に届く映像は、家を出た瞬間の絵と、柚月が自分で見た瞬間の絵だけ（動画ではない）。動物の作りは、
--   「その一枚に、どこに・どんな姿で写るか」と「どの一文になるか」で決める。動きの見栄えのためには作らない。
--   種類の決まりの aware は、柚月に気づいて顔を向ける距離（この内側へ歩いて来たら、こちらを見ていると知らせる）。
--   柚月がそばにいる間は、ほかの所へ行かない。
-- - ベンチに腰かけて待つと、そばまで寄ってくる。会った日が重なるほど、近くまで来る（familiar。種類ごと。減らない。数字は柚月に見せない）。
-- - 動物のしたことを、柚月のせいに読める書き方はしない。回数・急がせる語も書かない。
-- - 絵は renderer の役 "Animal"（属性 Kind・Pose。形は assets/animals/*.glb）。
do
    local GROUND = 0.05
    local KINDS = {
        squirrel = { prefix = "Squirrel_", group = "squirrel", ja = "リス", full = "エゾリス", count = 1,
            size = Vector3.new(1.0, 1.5, 1.0), run = 6.5, hopLen = 1.3, hopH = 0.32,
            aware = 7.5, near = 4.5, nearMin = 1.5, eatMax = 2 },
        shimaenaga = { prefix = "Bird_", group = "bird", ja = "白い小鳥", full = "シマエナガ。白くて丸い小鳥", count = 2,
            size = Vector3.new(0.75, 0.75, 0.75), run = 1.8, hopLen = 0.36, hopH = 0.14, fly = 11,
            aware = 6.5, near = 4.0, nearMin = 1.3 },
        shijukara = { prefix = "Bird_", group = "bird", ja = "小鳥", full = "シジュウカラ。頭の黒い小鳥", count = 2,
            size = Vector3.new(0.75, 0.75, 0.75), run = 1.8, hopLen = 0.36, hopH = 0.14, fly = 11,
            aware = 6.5, near = 4.0, nearMin = 1.3, eatMax = 1 },
        -- キツネは、ふだん柵の外の野原にいる（下の「キツネ」）。run は歩く速さ、dash は帰るときの速さ
        fox = { prefix = "Fox_", group = "fox", ja = "キツネ", full = "キタキツネ", count = 1,
            size = Vector3.new(1.2, 2.4, 1.2), run = 3.2, dash = 9.5, hopLen = 1.5, hopH = 0.1,
            aware = 14, near = 6, nearMin = 2.5,
            -- 立ち姿の形（fox_stand）は、顔だけ左へ向けている。立ち止まってこちらを見るときは、体をこの分だけ斜めにして、顔が柚月を向くようにする
            headTurn = -math.rad(50) },
    }
    local KIND_LIST = { "squirrel", "shimaenaga", "shijukara" }
    -- キツネを来る予定に入れるか。形（assets/animals/fox_stand.glb・fox_sit.glb）を置いたので true（2026-11-13）。
    -- false に戻すと、日付から決まる「どの動物が来るか」の割り振りが全体に変わる
    local FOX_SCHEDULED = true
    if FOX_SCHEDULED then table.insert(KIND_LIST, "fox") end
    local LOOK_SLOTS = { { 6.75, 8.0 }, { 11.5, 13.1 }, { 14.75, 16.0 } } -- 窓を見る時間帯にかかる訪れ（時）
    local OFF_SLOTS = { { 9.0, 10.5 }, { 13.3, 14.5 } } -- その時間帯を外した訪れ
    local OFF_CHANCE = 0.3
    -- 餌台にひまわりの種が置いてある日は、窓を見る時間帯を外した訪れが増える（カノン「餌で訪れを増やしていい」。
    -- 窓を見る時間帯の「4 日に 1 回」は変えない）。増えた分で来るのは、種を食べる動物（eatMax のある種類）だけ
    local OFF_CHANCE_FED = 0.8
    local EATERS = { "squirrel", "shijukara" }
    -- まれに来る種類（2026-11-16 カノン「年に1回しか起きないようなことが365種類必要」
    -- 「動物の種類を増やして、季節感とレアさを変えてもいい」「別に同時に来てもいい」）。
    -- 上の 4 日に 1 回の割り振り（KIND_LIST）には入れず、種類ごとに「その日に来るか」を別のくじで引く
    -- （くじの種に種類の名前が入る）。だから、行を足しても・消しても、ほかの種類の予定は動かない。
    -- ふだんの訪れやほかのまれな種類と同じ時間帯に重なれば、一緒に庭にいる。
    --   kind   … KINDS の名前。形（assets/animals/）と renderer の表（ANIMAL_FILES）をそろえてから足す
    --   months … 来る月（書かなければ一年じゅう）
    --   chance … その月の 1 日あたりの来やすさ（一年じゅう来る種類なら、1/365 で年に 1 回ほど）
    -- 来るのは窓を見る時間帯（LOOK_SLOTS）のどれか。雨・雷・みぞれの間は来ないのは、ふだんの訪れと同じ。
    -- 柚月への説明には書かない（先に知らせない。カノン「餌台については一切伝えてなかった」）。
    --
    -- まれに来る鳥（2026-11-16。小鳥と同じ動き）。違うのは、呼び名・一度に来る数・大きさ・種を食べるかどうかだけ。
    --   ja   … 窓から見えたときの呼び名（遠いので、色や形だけ。名前は書かない）
    --   full … 庭で見回したときの文（名前が分かる）
    --   h    … 大きさ（シジュウカラ 0.75 に合わせた比）
    --   eat  … 餌台のひまわりの種を食べる数（食べない鳥は nil。虫や木の実を食べる鳥）
    -- 会った日の数（familiar）は、種類ごと（2026-12-19 から。それまでは小鳥みんなで 1 つだった。下の familiar の説明）。
    -- 餌台の席は小鳥 2 羽まで。3 羽で来た鳥の 3 羽目は、席が空くのを待たずに、ほかの事をする
    -- （柚月が腰かけていれば、そばへ寄ってくる。食べない鳥がいても、種はそのまま残るだけ）
    do -- （この庭の台本は、一つの関数に置ける local に限りがあるので、中だけで使う関数は do の中に閉じる）
        local function rareBird(ja, full, count, h, eat)
            local k = h / 0.75
            return { prefix = "Bird_", group = "bird", ja = ja, full = full, count = count,
                size = Vector3.new(h, h, h), run = 1.8 * k, hopLen = 0.36 * k, hopH = 0.14 * k, fly = 11,
                aware = 6.5, near = 4.0, nearMin = 1.3, eatMax = eat }
        end
        -- スズメは、まれに来る鳥ではなく、昼の間いつも庭にいる（2026-12-19。下の「いつもいるスズメ」）。
        -- 餌台の種・ひまわりの頭の種は食べない（いつもいるので、食べると種がリスやシジュウカラまで残らない）
        KINDS.suzume = rareBird("茶色い小鳥", "スズメ。茶色い頭の小鳥", 3, 0.75, nil)
        -- 家の窓の文では名前で書く（2026-12-21 カノン: スズメのように誰でも知っている鳥は、窓でも名前。ほかの鳥は見た目の呼び名のまま）
        KINDS.suzume.windowJa = "スズメ"
        -- シジュウカラの呼び名は「小鳥」だけなので、窓ではほかの鳥と並んだときに分かるよう、見た目の呼び名にする（知らせの呼び名は「小鳥」のまま）
        KINDS.shijukara.windowJa = "頭の黒い小鳥"
        KINDS.yamagara = rareBird("橙色の小鳥", "ヤマガラ。おなかが橙色の小鳥", 1, 0.72, 1)
        KINDS.gojukara = rareBird("青灰色の小鳥", "ゴジュウカラ。背中が青灰色で、おなかの白い小鳥", 1, 0.70, 1)
        KINDS.kakesu = rareBird("翼に青の混じった鳥", "カケス。頭が茶色で、翼に青い羽のある鳥", 1, 1.25, nil)
        KINDS.tsugumi = rareBird("胸にまだらのある鳥", "ツグミ。胸に黒いまだらのある鳥", 1, 1.0, nil)
        KINDS.uso = rareBird("のどが桃色の小鳥", "ウソ。のどが桃色の、丸い小鳥", 2, 0.8, 1)
        KINDS.mahiwa = rareBird("黄色い小鳥", "マヒワ。黄色くて小さな鳥", 3, 0.65, 1)
        KINDS.atori = rareBird("胸が橙色の小鳥", "アトリ。胸が橙色で、頭の黒い小鳥", 3, 0.8, 1)
        KINDS.kirenjaku = rareBird("頭に冠のある鳥", "キレンジャク。頭に冠があり、尾の先が黄色い鳥", 3, 0.95, nil)
        KINDS.kibitaki = rareBird("黄色と黒の小鳥", "キビタキ。黄色と黒の小鳥", 1, 0.7, nil)
        KINDS.ooruri = rareBird("青い小鳥", "オオルリ。青い小鳥", 1, 0.82, nil)
        KINDS.benimashiko = rareBird("赤い小鳥", "ベニマシコ。赤い小鳥", 1, 0.75, nil)
        KINDS.nobitaki = rareBird("黒と橙色の小鳥", "ノビタキ。頭が黒く、胸が橙色の小鳥", 1, 0.68, nil)
    end
    -- まれに来る動物（2026-11-17 カノン「キミの選んだ5体でやってみよう」）。動きは、前からいる動物の型を借りる（group）。
    --   シマリス … リスの型。 ユキウサギ・シカ・子ギツネ … キツネの型（柵の外の野原を歩く）。 アマガエル … 池の型（下の「カエル」）
    -- 型を借りる種類の決まり:
    --   ja      … 窓と知らせでの呼び名（リスの型・キツネの型の文は、ここから取る。型の名前を決め打ちで書かない）
    --   walk / idle … 見回したときの文の、歩いているとき・立ち止まっているときの言い方（キツネの型。書かなければキツネと同じ）
    --   stayOut … 柵を越えない（会った日が重なっても、柵のすぐ外まで）
    --   stands  … 座らない（寄ってきても、立ったまま）
    --   gap     … 寄ってきたときに柵から取る幅（体の大きな動物は広く）
    --   wet     … 雨の間だけ来る（ほかの動物は、雨の間は来ない）
    -- 会った日の数（familiar）は、種類ごと（小鳥と同じ。2026-12-19 までは型ごとに 1 つだった）
    KINDS.shimarisu = { prefix = "Chipmunk_", group = "squirrel", ja = "縞のあるリス", full = "エゾシマリス。背中に縞のある、小さなリス", count = 1,
        size = Vector3.new(0.7, 0.95, 0.7), run = 6.0, hopLen = 0.85, hopH = 0.2,
        aware = 7.5, near = 4.5, nearMin = 1.5, eatMax = 2 }
    KINDS.yukiusagi = { prefix = "Hare_", group = "fox", ja = "白いウサギ", full = "エゾユキウサギ。冬の白い毛のウサギ", count = 1,
        size = Vector3.new(1.0, 1.7, 1.0), run = 3.0, dash = 10, hopLen = 1.1, hopH = 0.3,
        aware = 15, near = 7, nearMin = 3, stayOut = true, walk = "跳ねている", idle = "じっとしている" }
    KINDS.ezoshika = { prefix = "Deer_", group = "fox", ja = "シカ", full = "エゾシカ", count = 1,
        size = Vector3.new(1.6, 4.2, 1.6), run = 2.6, dash = 11, hopLen = 2.2, hopH = 0.06,
        aware = 18, near = 8, nearMin = 4, stayOut = true, stands = true, gap = 3.0, idle = "あたりを見回している",
        -- 形（ezoshika）は、顔だけ左へ向けている。こちらを見るときは、キツネと同じように体を斜めにする
        headTurn = -math.rad(65) }
    KINDS.kogitsune = { prefix = "Fox_", group = "fox", ja = "子ギツネ", full = "キタキツネの子", count = 1,
        size = Vector3.new(0.9, 1.5, 0.9), run = 3.0, dash = 8.5, hopLen = 1.0, hopH = 0.12,
        aware = 11, near = 5, nearMin = 2.0 }
    KINDS.amagaeru = { prefix = "Frog_", group = "frog", ja = "緑の小さなカエル", full = "ニホンアマガエル。緑色の小さなカエル", count = 1,
        size = Vector3.new(0.55, 0.55, 0.55), run = 2.2, hopLen = 0.7, hopH = 0.3,
        aware = 6.0, wet = true }
    -- 来る月と来やすさ。月は北海道でのおおよその時期（旭川に絞った記録は見つけられていない。違っていたら、ここの数字だけ直す）。
    -- 来やすさの右に書いた回数は、雨の日を引く前の、年あたりの見込み
    local RARE = {
        { kind = "yamagara", chance = 0.011 }, -- 一年じゅう。年 4 回
        { kind = "gojukara", chance = 0.008 }, -- 一年じゅう。年 3 回
        { kind = "kakesu", months = { 9, 10, 11, 12, 1, 2, 3, 4 }, chance = 0.008 }, -- 秋から春に里へ下りる。年 2 回
        { kind = "tsugumi", months = { 10, 11, 12, 1, 2, 3, 4 }, chance = 0.014 }, -- 冬鳥。年 3 回
        { kind = "uso", months = { 11, 12, 1, 2, 3, 4 }, chance = 0.011 }, -- 冬に里へ下りる。年 2 回
        { kind = "mahiwa", months = { 10, 11, 12, 1, 2, 3, 4 }, chance = 0.009 }, -- 冬鳥。年 2 回
        { kind = "atori", months = { 10, 11, 4, 5 }, chance = 0.016 }, -- 渡りの途中。年 2 回
        { kind = "kirenjaku", months = { 11, 12, 1, 2, 3 }, chance = 0.0033 }, -- 冬鳥。来ない年もある（2 年に 1 回）
        { kind = "kibitaki", months = { 5, 6, 7, 8, 9 }, chance = 0.013 }, -- 夏鳥。年 2 回
        { kind = "ooruri", months = { 5, 6, 7, 8 }, chance = 0.008 }, -- 夏鳥。年 1 回
        { kind = "benimashiko", months = { 5, 6, 7, 8, 9, 10 }, chance = 0.011 }, -- 北海道では夏鳥。年 2 回
        { kind = "nobitaki", months = { 5, 6, 7, 8, 9 }, chance = 0.013 }, -- 夏鳥。年 2 回
        -- まれに来る動物（2026-11-17）。slots は、来る時間帯を LOOK_SLOTS の番号で絞る（書かなければ 3 つのどれか）
        { kind = "shimarisu", months = { 4, 5, 6, 7, 8, 9, 10 }, chance = 0.025 }, -- 冬は冬眠。年 5 回
        { kind = "yukiusagi", months = { 11, 12, 1, 2, 3 }, chance = 0.01, slots = { 1 } }, -- 白い冬毛の間。朝だけ。年 1〜2 回
        { kind = "kogitsune", months = { 5, 6, 7 }, chance = 0.02 }, -- 巣穴から出てくる時期。年 2 回
        { kind = "ezoshika", chance = 0.005, slots = { 1, 3 } }, -- 一年じゅう。朝か午後。年 2 回
        -- 雨の間だけ来る（wet）。くじに当たった日のうち、その時間帯に雨が降っている日だけなので、年 1〜2 回の見込み
        { kind = "amagaeru", months = { 5, 6, 7, 8, 9 }, chance = 0.1 },
    }
    local EAT_SECONDS = 30 -- 種をひとつ食べ終えるまで（これに 0〜15 秒を足す）
    local FAMILIAR_MAX = 12
    local SIT_CALM_SECONDS = 12 -- 腰かけてこれだけたつと、落ち着いたと見て寄ってくる
    local CLING_Y = 2.3 -- リスがつかまる幹の高さ
    local POST_TOP = 1.6 -- 柵の柱の上

    local animals = {} -- part -> a
    -- 会った日の数（familiar）と、最後に会った日（metDay）。どちらも種類（KINDS の名前）ごと。
    -- 2026-12-19 から種類ごと（カノン「鳥ごとに数値を持てばいいと思う」「この庭は長ければ10年単位で使う」）。
    -- それまでは型（squirrel・bird・fox・frog）ごとに 1 つで、年に 1 回の鳥も、シマエナガに会った日の分だけ近くまで来ていた。
    -- 種類ごとなら、まれに来る種類は、会った日が少ないぶん遠いまま（何年もかけて、少しずつ近くなる）
    local familiar = {} -- 種類 -> 会った日の数
    local metDay = {} -- 種類 -> 最後に会った日（"YYYY-MM-DD"）
    local GROUPS = { "squirrel", "bird", "fox", "frog" }
    -- 型ごとの数だった頃の保存（met・day が型の名前）から引き継ぐ先。数えていた日のほとんどは、ふだん来る種類に会った日なので、そこへ渡す
    -- （まれに来る種類は 0 から数える）
    local FROM_GROUP = { squirrel = { "squirrel" }, bird = { "shimaenaga", "shijukara" }, fox = { "fox" }, frog = { "amagaeru" } }
    -- 始めた訪れ: seed -> その訪れが終わる時刻。同じ訪れを二度始めない（来ている間の雨で帰ったあとも、戻らない）。
    -- 訪れは重なることがあるので、一つではなく表で持つ。庭を起動し直すと空になる（時間帯の中なら、また来る）
    local spawned = {}
    local lastNotice = { text = "", at = 0 }

    objectsExtra.animals = {
        -- 種類ごとの数は kinds に置く。met・day には、前の台本に戻したとき向けの型ごとの数も書いておく。
        -- 前の台本は kinds を読み捨てて保存し直すので、そのあと今の台本で読むと、型ごとの数が FROM_GROUP の種類みんなへ渡る。
        -- だから型ごとの数は、引き継ぎ先の種類のうち、数のいちばん小さい種類の数と日にする（Codex 1・2 巡目）:
        -- ほかの種類（スズメ・まれな種類）の数を混ぜたり、シマエナガの数でシジュウカラを埋めたりすると、会っていない鳥が近くまで来る。
        -- いちばん小さい数なら、往復で増える種類は無く、ほかの種類が小さい側（遠いまま）に戻るだけ。
        -- 同じ数なら新しい日を書く（古い日だと、往復のあと同じ日の出会いをもう一度数えて増える。Codex 3 巡目）
        save = function()
            local met, day = {}, {}
            for k, n in pairs(familiar) do met[k] = n end
            for k, d in pairs(metDay) do day[k] = d end
            local gMet, gDay = {}, {}
            for _, g in ipairs(GROUPS) do
                gMet[g], gDay[g] = 0, ""
                local first = true
                for _, k in ipairs(FROM_GROUP[g] or {}) do
                    local n, d = familiar[k] or 0, metDay[k] or ""
                    if first or n < gMet[g] or (n == gMet[g] and d > gDay[g]) then gMet[g], gDay[g] = n, d end
                    first = false
                end
            end
            return { met = gMet, day = gDay, kinds = { met = met, day = day } }
        end,
        restore = function(v)
            if type(v) ~= "table" then return end
            for k in pairs(familiar) do familiar[k] = nil end
            for k in pairs(metDay) do metDay[k] = nil end
            -- kinds は、met が表で、読める数が 1 つでもあるときだけ使う（形の崩れた kinds で、型ごとの数まで捨てないように。Codex 1・2 巡目）。
            -- 読める数が無ければ、型ごとの数から引き継ぐ（今の台本の保存なら、型ごとの数も小さい側なので、増える種類は無い）
            if type(v.kinds) == "table" and type(v.kinds.met) == "table" then
                local got = false
                for k, n in pairs(v.kinds.met) do
                    if type(k) == "string" and tonumber(n) then
                        familiar[k] = clampValue(math.floor(tonumber(n)), 0, FAMILIAR_MAX)
                        got = true
                    end
                end
                if got then
                    if type(v.kinds.day) == "table" then
                        for k, s in pairs(v.kinds.day) do
                            if type(k) == "string" and type(s) == "string" then metDay[k] = s end
                        end
                    end
                    return
                end
            end
            -- 型ごとの数だった頃の保存: ふだん来る種類へ引き継ぐ
            for g, list in pairs(FROM_GROUP) do
                local n = type(v.met) == "table" and tonumber(v.met[g]) or nil
                local s = type(v.day) == "table" and v.day[g] or nil
                for _, k in ipairs(list) do
                    if n then familiar[k] = clampValue(math.floor(n), 0, FAMILIAR_MAX) end
                    if type(s) == "string" and s ~= "" then metDay[k] = s end
                end
            end
        end,
    }

    -- 会った日を数える（1 日に 1 回）。数えたあとの、その種類の数を返す
    local function meet(kind)
        local date = os.date("!%Y-%m-%d", os.time() + JST_OFFSET)
        if metDay[kind] ~= date then
            metDay[kind] = date
            familiar[kind] = math.min(FAMILIAR_MAX, (familiar[kind] or 0) + 1)
        end
        return familiar[kind] or 0
    end

    local function dayIndexOf(t)
        return math.floor((t + JST_OFFSET) / 86400)
    end

    -- その日の訪れ: { kind, t0, t1, seed, look（窓を見る時間帯か） } の並び
    local function planFor(dayIndex)
        local dayStart = dayIndex * 86400 - JST_OFFSET
        local out = {}
        local block = math.floor(dayIndex / 4)
        local rb = prng("animals:block:" .. block)
        local sightDay = block * 4 + math.floor(rb() * 4) % 4
        local slot = LOOK_SLOTS[1 + math.floor(rb() * #LOOK_SLOTS) % #LOOK_SLOTS]
        local kind = KIND_LIST[1 + math.floor(rb() * #KIND_LIST) % #KIND_LIST]
        if sightDay == dayIndex then
            table.insert(out, { kind = kind, t0 = dayStart + slot[1] * 3600, t1 = dayStart + slot[2] * 3600,
                seed = "animals:look:" .. dayIndex, look = true })
        end
        local rd = prng("animals:day:" .. dayIndex)
        -- 乱数は、訪れが無い日も同じ 3 つを順に引く（種の有無で、もとの予定がずれないように）
        local roll, pickSlot, pickKind = rd(), rd(), rd()
        local s2 = OFF_SLOTS[1 + math.floor(pickSlot * #OFF_SLOTS) % #OFF_SLOTS]
        if roll < OFF_CHANCE then
            local k2 = KIND_LIST[1 + math.floor(pickKind * #KIND_LIST) % #KIND_LIST]
            table.insert(out, { kind = k2, t0 = dayStart + s2[1] * 3600, t1 = dayStart + s2[2] * 3600,
                seed = "animals:off:" .. dayIndex, look = false })
        elseif roll < OFF_CHANCE_FED then
            -- 餌台に種が置いてあるときだけの訪れ（来る時刻になったときに、種があるかを見る）
            local k2 = EATERS[1 + math.floor(pickKind * #EATERS) % #EATERS]
            table.insert(out, { kind = k2, t0 = dayStart + s2[1] * 3600, t1 = dayStart + s2[2] * 3600,
                seed = "animals:fed:" .. dayIndex, look = false, fed = true })
        end
        -- まれに来る種類（上の RARE）。種類ごとに別のくじなので、上の予定とは関わりなく足す
        local month = tonumber(os.date("!%m", dayStart + JST_OFFSET))
        for _, row in ipairs(RARE) do
            if KINDS[row.kind] and snowHooks.inMonths(row.months, month) then
                local seed = "animals:rare:" .. row.kind .. ":" .. dayIndex
                local rr = prng(seed)
                local hit, pick = rr(), rr()
                if hit < (tonumber(row.chance) or 0) then
                    -- 時間帯を絞っていない行は、前と同じ番号になる（3 つのどれか）
                    local n = row.slots and #row.slots or #LOOK_SLOTS
                    local i = 1 + math.floor(pick * n) % n
                    local s3 = LOOK_SLOTS[row.slots and row.slots[i] or i] or LOOK_SLOTS[1]
                    table.insert(out, { kind = row.kind, t0 = dayStart + s3[1] * 3600, t1 = dayStart + s3[2] * 3600,
                        seed = seed, look = true, rare = true })
                end
            end
        end
        return out
    end

    local function outsidePlayer()
        for _, player in ipairs(Players:GetPlayers()) do
            local hrp = getHumanoidRootPart(player)
            if hrp and hrp:GetAttribute("AtHome") ~= true then return player, hrp end
        end
        return nil, nil
    end

    local function notice(text)
        local now = os.time()
        if text == lastNotice.text and now - lastNotice.at < 4 then return end
        lastNotice.text, lastNotice.at = text, now
        for _, player in ipairs(Players:GetPlayers()) do
            local hrp = getHumanoidRootPart(player)
            if hrp and hrp:GetAttribute("AtHome") ~= true then
                player:SetAttribute("NoticeText", text)
                player:SetAttribute("NoticeId", (tonumber(player:GetAttribute("NoticeId")) or 0) + 1)
            end
        end
    end

    local function dist2(ax, az, bx, bz)
        return math.sqrt((ax - bx) ^ 2 + (az - bz) ^ 2)
    end

    local function nearTree(x, z, within)
        local best, bd = nil, within or math.huge
        for _, tr in ipairs(partsWithRole("Tree")) do
            local d = dist2(x, z, tr.Position.X, tr.Position.Z)
            if d < bd then best, bd = tr, d end
        end
        return best, bd
    end

    local function whereOf(a)
        if a.mode == "table" then return "餌台の上" end
        if a.mode == "head" then return "ひまわりの頭" end
        if a.def.group == "frog" then return a.mode == "water" and "池の中" or (a.mode == "pad" and "睡蓮の葉の上" or "池のふち") end
        if a.def.group == "fox" then return a.mode == "ground" and "芝生" or "柵の外の野原" end
        if a.mode == "tree" then return "木の幹" end
        if a.mode == "post" then return "柵の上" end
        if a.def.group == "squirrel" and nearTree(a.x, a.z, 2.6) then return "木の根もと" end
        return "芝生"
    end

    local function describe(a)
        local d = a.def
        local text
        if d.group == "frog" then
            if a.leaving then
                text = "池の水の中へもぐっていく。"
            elseif a.flight then
                text = "跳ねている。"
            elseif a.mode == "water" then
                text = "池の水から、顔だけ出している。"
            elseif a.mode == "pad" then
                text = a.wary and "池の睡蓮の葉の上に座って、こちらを見ている。" or "池の睡蓮の葉の上に座っている。"
            elseif a.wary then
                text = "池のふちに座って、こちらを見ている。"
            else
                text = "池のふちに座っている。"
            end
            text = d.full .. "。" .. text
        elseif d.group == "fox" then
            local inYardNow = a.mode == "ground"
            local walk, idle = d.walk or "歩いている", d.idle or "地面の匂いをかいでいる"
            if a.leaving then
                text = "野原の向こうへ駆けていく。"
            elseif a.flight then
                text = "柵を跳び越えている。"
            elseif a.path then
                text = inYardNow and ("芝生を" .. walk .. "。") or ("柵の外の野原を" .. walk .. "。")
            elseif a.close then
                if a.closeAt == "field" then
                    text = "近くまで来て" .. (d.stands and "立ち止まり" or "座り") .. "、こちらを見ている。"
                elseif inYardNow then
                    text = "すぐそばまで来て座り、こちらを見ている。"
                else
                    text = d.stands and "柵のすぐ外に立って、こちらを見ている。" or "柵のすぐ外に座って、こちらを見ている。"
                end
            elseif a.wary then
                text = inYardNow and "芝生に立って、こちらを見ている。" or "柵の外の野原に立ち止まって、こちらを見ている。"
            else
                text = inYardNow and ("芝生で、" .. idle .. "。") or ("柵の外の野原で、" .. idle .. "。")
            end
            text = d.full .. "。" .. text
        elseif a.leaving then
            text = d.full .. "。" .. (d.group == "squirrel" and "野原の方へ駆けていく。" or "野原の方へ飛んでいく。")
        elseif a.climbing and (a.path or a.flight) then
            text = d.full .. "。" .. (a.treeName or "木") .. " の幹へ上がっていく。"
        elseif a.flight and d.group == "bird" then
            text = d.full .. "。庭の上を飛んでいる。"
        elseif a.path and d.group == "squirrel" then
            text = d.full .. "。芝生を駆けている。"
        elseif a.mode == "table" then
            text = d.full .. "。餌台の上で、ひまわりの種を" .. (d.group == "squirrel" and "食べている。" or "ついばんでいる。")
        elseif a.mode == "head" then
            text = d.full .. "。ひまわりの頭にとまって、種をついばんでいる。"
        elseif d.group == "squirrel" then
            if a.mode == "tree" then
                text = d.full .. "。" .. (a.treeName or "木") .. (a.wary and " の幹につかまって、こちらを見ている。" or " の幹につかまっている。")
            elseif a.close then
                text = d.full .. "。すぐそばまで来て、後ろ足で立って、こちらを見上げている。"
            elseif a.wary then
                text = d.full .. "。後ろ足で立って、こちらを見ている。"
            else
                text = d.full .. "。" .. whereOf(a) .. "で、地面の匂いをかいでいる。"
            end
        else
            if a.mode == "post" then
                text = d.full .. (a.wary and "。柵の上にとまって、こちらを見ている。" or "。柵の上にとまっている。")
            elseif a.close then
                text = d.full .. "。すぐそばの芝生まで降りてきて、地面をついばんでいる。"
            elseif a.wary then
                text = d.full .. "。芝生に降りて、こちらを見ている。"
            else
                text = d.full .. "。芝生に降りて、地面をついばんでいる。"
            end
        end
        setAttr(a.part, "Description", text)
        setAttr(a.part, "Where", whereOf(a))
    end

    local function place(a)
        local dx, dz = math.sin(a.yaw), math.cos(a.yaw)
        if math.abs(dx) < 0.002 then dx = 0.002 end -- ちょうど南北を向いた CFrame は、エンジンが描画へ向きを送らない
        local pos = Vector3.new(a.x, a.y + a.def.size.Y / 2, a.z)
        a.part.CFrame = CFrame.lookAt(pos, pos + Vector3.new(dx, 0, dz))
        setAttr(a.part, "Pose", a.pose)
    end

    local function face(a, x, z)
        if dist2(a.x, a.z, x, z) > 0.05 then a.yaw = atan2(x - a.x, z - a.z) end
    end

    local function remove(a)
        animals[a.part] = nil
        if a.part.Parent then a.part:Destroy() end
    end

    -- 地面を points（{x, z} の並び）に沿って走る
    local function runAlong(a, points, speed, onArrive)
        a.path, a.pathI, a.speed, a.onArrive, a.flight = points, 1, speed, onArrive, nil
        a.pose = (a.def.group == "squirrel" or a.def.group == "fox") and "run" or "stand"
        describe(a)
    end

    -- (x, y, z) へ、山なりに飛ぶ（peak 0 ならまっすぐ: 幹の上り下り）
    local function flyTo(a, x, y, z, speed, peak, pose, onArrive)
        local len = math.sqrt((x - a.x) ^ 2 + (y - a.y) ^ 2 + (z - a.z) ^ 2)
        a.flight = { x0 = a.x, y0 = a.y, z0 = a.z, x1 = x, y1 = y, z1 = z, t = 0, dur = math.max(0.25, len / speed), peak = peak }
        a.path, a.onArrive = nil, onArrive
        a.pose = pose
        if peak > 0 then face(a, x, z) end
        describe(a)
    end

    local function lawnSpot(r, awayX, awayZ, awayR)
        local boxes = avoidBoxes()
        for _ = 1, 8 do
            local q = freePoint(boxes, r, -17, 17, -21, 6)
            if q and (not awayX or dist2(q[1], q[2], awayX, awayZ) > awayR) then return q end
        end
        return nil
    end

    local function treeSpot(r, awayX, awayZ, awayR)
        local list = {}
        for _, tr in ipairs(partsWithRole("Tree")) do
            local p = tr.Position
            if p.X > -19 and p.X < 19 and p.Z > -23 and p.Z < 9 and (not awayX or dist2(p.X, p.Z, awayX, awayZ) > awayR) then
                table.insert(list, tr)
            end
        end
        if #list == 0 then return nil end
        local tr = list[1 + math.floor(r() * #list) % #list]
        -- 根もとのまわりで、物（花壇・岩など）に重ならない所を選ぶ（そばで見た絵で、花壇にめり込んで写らないように。
        -- 試しの庭で、花壇の角に重なって立っていた。2026-11-17）。空いた所が無ければ、この木はやめる
        local boxes = avoidBoxes()
        for _ = 1, 8 do
            local ang = r() * math.pi * 2
            local x, z = tr.Position.X + math.cos(ang) * 1.3, tr.Position.Z + math.sin(ang) * 1.3
            if not insideAny(boxes, x, z) then return { x, z } end
        end
        return nil
    end

    local function postSpot(r, awayX, awayZ, awayR)
        local posts = partsWithRole("FencePost")
        local best, bd = nil, -1
        for _ = 1, 6 do
            local p = posts[1 + math.floor(r() * #posts) % math.max(1, #posts)]
            if p then
                local d = awayX and dist2(p.Position.X, p.Position.Z, awayX, awayZ) or r() * 10
                if d > bd then best, bd = p, d end
            end
        end
        if best and awayX and bd < awayR then return nil end
        return best
    end

    local function settle(a, mode)
        a.mode = mode
        a.toTable = nil
        a.headPart = nil
        a.climbing = false
        a.path, a.flight, a.onArrive = nil, nil, nil
        -- リスは、ふだんは四つ足（run の形）。こちらを見ている間だけ、後ろ足で立つ（sit の形）
        if a.def.group == "fox" then
            a.pose = a.close and "sit" or "run" -- キツネは、寄ってきて落ち着いたときだけ座る
        elseif a.def.group == "frog" then
            a.pose = "sit"
        else
            a.pose = a.def.group == "squirrel" and (mode == "tree" and "cling" or ((a.wary or a.close) and "sit" or "run")) or "stand"
        end
        a.nextWander = os.clock() + 6 + a.r() * 14
        describe(a)
        place(a)
    end

    local function goGround(a, q, speed)
        local boxes = avoidBoxes()
        local pts = routed(boxes, { { a.x, a.z }, q })
        table.remove(pts, 1)
        if #pts == 0 then settle(a, "ground") return end
        runAlong(a, pts, speed, function() settle(a, "ground") end)
    end

    -- 地面のどこかへ移る（幹・柵の上にいるときは、まず降りる）
    local function toGround(a, q)
        if not q then
            a.nextWander = os.clock() + 3
            return
        end
        a.wary = false
        if a.def.group == "squirrel" then
            if a.mode == "tree" then
                flyTo(a, a.x, GROUND, a.z, 5, 0, "cling", function()
                    a.mode = "ground" -- 降りたら、もう幹の上ではない（走っている間の居場所の文が「木の幹」のままにならないように）
                    goGround(a, q, a.def.run)
                end)
            else
                goGround(a, q, a.def.run)
            end
        else
            if a.mode == "post" or dist2(a.x, a.z, q[1], q[2]) > 3 then
                flyTo(a, q[1], GROUND, q[2], a.def.fly, 1.2, "fly", function() settle(a, "ground") end)
            else
                goGround(a, q, a.def.run)
            end
        end
    end

    -- リスが、いまいる根もとの木の幹に上がって、つかまる（居場所のひとつ。2026-11-17 までは「近づくと幹へ離れる」動きだった）。
    -- 上がることにしたら true
    local function climb(a)
        local best = nearTree(a.x, a.z, 2.6)
        if not best then return false end
        local tx, tz = best.Position.X, best.Position.Z
        local len = math.max(0.01, dist2(a.x, a.z, tx, tz))
        local bx, bz = tx + (a.x - tx) / len * 0.62, tz + (a.z - tz) / len * 0.62 -- 幹の、来た側の面
        a.treeName = best.Name
        a.wary = false
        runAlong(a, { { bx, bz } }, a.def.run, function()
            face(a, tx, tz)
            flyTo(a, a.x, CLING_Y, a.z, 6, 0, "cling", function() settle(a, "tree") end)
        end)
        a.climbing = true -- settle が戻す。走っている途中で止まったとき（下の greet）も、settle を通る
        describe(a)
        return true
    end

    -- 柚月が歩いて近づいてきたとき: 離れずに、その場でこちらを見る（2026-11-17 カノン: 柚月は状況を動画で見ているわけではないので、
    -- 近づくと離れる仕様には意味がない）。柚月に届く映像は、家を出た瞬間の絵と、自分で見た瞬間の絵だけ。
    -- 近づくと離れる作りだと、そばで見た絵に動物が写らない。だから、近づかれた動物は、そこにいて、顔を向ける。
    -- - 走っている途中なら、その場で止まる（飛んでいる途中・餌台へ向かう途中は、着いてから）。
    -- - 知らせは、近づくたびに 1 回（a.greeted。柚月がそばを離れると戻る）。その場の姿を、そのまま一文で言う。
    -- - 止まるのは、知らせを出したあとでも、毎回（Codex 1 巡目: 知らせを 1 回にする印で、止まることまで抑えていた。
    --   柚月が少し離れて動物が歩き出し、また近づいたときに、止まらずに行ってしまう）。text が nil なら、止まるだけ。
    -- 呼ぶ側は、a.flight == nil と a.toTable でないことを確かめてから呼ぶ。where は、いまの居場所（ground・field など）
    local function greet(a, where, text)
        a.greeted = true
        a.wary = true
        if a.path then settle(a, where) end
        if text then notice(text) end
    end

    ------------------------------------------------------------------------
    -- キツネ（2026-11-13 カノン了承）: リスや小鳥と違い、ふだんは庭の中まで入らない。
    -- - 柵の外の野原を歩き、ときどき立ち止まってこちらを見る。
    -- - 柚月が歩いて近づいても、離れない。立ち止まって、こちらを見る（2026-11-17。上の greet）。
    --   柚月がそばにいる間は、歩き出さない（そばで見た絵に、写っているように）。
    -- - ベンチに腰かけて待つと、柵のすぐ外まで来て座る。
    --   会った日が FOX_IN_DAYS 日重なると、柵を跳び越えて、そばまで来て座る。
    local FOX_IN_DAYS = 3
    local YARD = { x0 = -20, x1 = 20, z0 = -24, z1 = 10 } -- 柵の内側（芝生）。北（z1 の側）は家なので、キツネは通らない

    local function inYard(x, z)
        return x > YARD.x0 and x < YARD.x1 and z > YARD.z0 and z < YARD.z1
    end

    -- 柵を跳び越える所の内か外に物（物置など）があるときは、柵に沿って、いちばん近い空いた所へずらす
    local function clearGate(g)
        local boxes = avoidBoxes()
        local k = (g.out[1] == g.at[1]) and 1 or 2 -- 南の柵は x、東西の柵は z にずらす
        local lo, hi = (k == 1) and YARD.x0 + 1.5 or YARD.z0 + 1.5, (k == 1) and YARD.x1 - 1.5 or 8
        for n = 0, 40 do
            for _, s in ipairs(n == 0 and { 0 } or { -n, n }) do
                local v = g.at[k] + s * 0.5
                if v >= lo and v <= hi then
                    local inn, out = { g.inn[1], g.inn[2] }, { g.out[1], g.out[2] }
                    inn[k], out[k] = v, v
                    if not insideAny(boxes, inn[1], inn[2]) and not insideAny(boxes, out[1], out[2]) then
                        g.at[k], g.inn, g.out = v, inn, out
                        return g
                    end
                end
            end
        end
        return g
    end

    -- (x, z) にいちばん近い柵（南・東・西）の、外の点 out と内の点 inn（柵から gap だけ離れた所）。
    -- awayX を渡すと、そこから 5 より近い所の柵は後回しにする
    local function fenceGate(x, z, gap, awayX, awayZ)
        local cx, cz = clampValue(x, YARD.x0 + 1.5, YARD.x1 - 1.5), clampValue(z, YARD.z0 + 1.5, 4)
        local c = {
            { at = { cx, YARD.z0 }, out = { cx, YARD.z0 - gap }, inn = { cx, YARD.z0 + gap } },
            { at = { YARD.x0, cz }, out = { YARD.x0 - gap, cz }, inn = { YARD.x0 + gap, cz } },
            { at = { YARD.x1, cz }, out = { YARD.x1 + gap, cz }, inn = { YARD.x1 - gap, cz } },
        }
        local best, bd = c[1], math.huge
        for _, g in ipairs(c) do
            local d = dist2(x, z, g.at[1], g.at[2])
            if awayX and dist2(awayX, awayZ, g.at[1], g.at[2]) < 5 then d = d + 100 end
            if d < bd then best, bd = g, d end
        end
        return clearGate(best)
    end

    -- 野原の中の、柵に近い所（南の野原が多め）
    local function fieldSpot(r, awayX, awayZ, awayR)
        for _ = 1, 10 do
            local s = r()
            local q
            if s < 0.6 then
                q = { -24 + r() * 48, YARD.z0 - 3 - r() * 8 }
            elseif s < 0.8 then
                q = { YARD.x0 - 3 - r() * 7, -22 + r() * 22 }
            else
                q = { YARD.x1 + 3 + r() * 7, -22 + r() * 22 }
            end
            if not awayX or dist2(q[1], q[2], awayX, awayZ) > awayR then return q end
        end
        return nil
    end

    -- キツネが歩いてよいのは、柵（と、その外 KEEP まで）の外。そこを、南（S）・西と東（L / R）の 3 つの帯に分けて考える。
    -- 同じ帯の 2 点を結ぶ線は、柵の内側を通らない（帯はどれも、柵の内側と重ならないまっすぐな区切りの外側）。
    -- 帯が違う 2 点のあいだは、南の角（2 つの帯の両方に入っている点）を回る。北（家の側）は、どの帯でもないので通らない
    local KEEP = 1.0
    local CORNER_L = { YARD.x0 - 5, YARD.z0 - 5 }
    local CORNER_R = { YARD.x1 + 5, YARD.z0 - 5 }
    local function zonesOf(x, z)
        return z <= YARD.z0 - KEEP, x <= YARD.x0 - KEEP, x >= YARD.x1 + KEEP
    end
    local function shareZone(p, q)
        local ps, pl, pr = zonesOf(p[1], p[2])
        local qs, ql, qr = zonesOf(q[1], q[2])
        return (ps and qs) or (pl and ql) or (pr and qr)
    end
    -- どの帯にも入っていない点（柵の内側・柵から KEEP 以内）を、いちばん近い帯の中へ出す
    local function pushOut(p)
        local inS, inL, inR = zonesOf(p[1], p[2])
        if inS or inL or inR then return { p[1], p[2] } end
        local g = KEEP + 0.2
        local c = { { p[1], YARD.z0 - g }, { YARD.x0 - g, p[2] }, { YARD.x1 + g, p[2] } }
        local best, bd = c[1], math.huge
        for _, q in ipairs(c) do
            local d = dist2(p[1], p[2], q[1], q[2])
            if d < bd then best, bd = q, d end
        end
        return best
    end
    -- p から q へ帯をまたぐとき、回る角を out に足す（p・q は、どれかの帯に入っている点）
    local function addCorners(out, p, q)
        if shareZone(p, q) then return end
        if shareZone(p, CORNER_L) and shareZone(CORNER_L, q) then
            table.insert(out, { CORNER_L[1], CORNER_L[2] })
        elseif shareZone(p, CORNER_R) and shareZone(CORNER_R, q) then
            table.insert(out, { CORNER_R[1], CORNER_R[2] })
        elseif shareZone(p, CORNER_L) then
            table.insert(out, { CORNER_L[1], CORNER_L[2] })
            table.insert(out, { CORNER_R[1], CORNER_R[2] })
        else
            table.insert(out, { CORNER_R[1], CORNER_R[2] })
            table.insert(out, { CORNER_L[1], CORNER_L[2] })
        end
    end

    -- 野原の中を q まで行く道。柵を越えるのは跳び越える所だけなので、この道は点も線も柵の内側を通らない
    local function fieldPath(a, q)
        local start = pushOut({ a.x, a.z })
        local goal = pushOut(q)
        local way = { { a.x, a.z } }
        if dist2(start[1], start[2], a.x, a.z) > 0.05 then table.insert(way, start) end
        addCorners(way, start, goal)
        table.insert(way, goal)
        local raw = routed(avoidBoxes(), way)
        -- 物をよける回り道の点も帯の中へ出し、帯をまたぐ所には角を足す
        local pts = {}
        local prev = start
        for k = 2, #raw do
            local w = pushOut(raw[k])
            if dist2(w[1], w[2], prev[1], prev[2]) > 0.05 or k == 2 then
                addCorners(pts, prev, w)
                table.insert(pts, w)
                prev = w
            end
        end
        -- 道の点が多すぎて終わりが切れたときも、行き先までつなぐ
        if dist2(prev[1], prev[2], goal[1], goal[2]) > 0.05 then
            addCorners(pts, prev, goal)
            table.insert(pts, goal)
        end
        -- いまいる所がそのまま行き先なら、歩かない
        if #pts == 1 and dist2(a.x, a.z, pts[1][1], pts[1][2]) <= 0.05 then return {} end
        return pts
    end

    -- 庭の中から、近い柵を跳び越えて野原へ出る。出たら done を呼ぶ
    local function foxOut(a, speed, awayX, awayZ, done)
        a.mode = "ground"
        local g = fenceGate(a.x, a.z, 1.6, awayX, awayZ)
        local function hop()
            flyTo(a, g.out[1], GROUND, g.out[2], 7, 1.4, "run", function()
                a.mode = "field"
                done()
            end)
        end
        local pts = routed(avoidBoxes(), { { a.x, a.z }, g.inn })
        table.remove(pts, 1)
        if #pts == 0 then hop() else runAlong(a, pts, speed, hop) end
    end

    local function leave(a, tell)
        if a.leaving then return end
        a.leaving, a.close, a.wary, a.climbing = true, false, false, false
        a.toTable = nil
        a.headPart = nil
        local e = edgePoint(a.r)
        if a.def.leave then
            a.def.leave(a, tell) -- 型の中に帰り方を持つ種類（カエル）
        elseif a.def.group == "fox" then
            if tell then notice(a.def.ja .. "は、野原の向こうへ帰っていきました。") end
            local function go()
                a.mode = "field"
                local pts = fieldPath(a, e)
                if #pts == 0 then remove(a) return end
                runAlong(a, pts, a.def.dash, function() remove(a) end)
            end
            if inYard(a.x, a.z) then foxOut(a, a.def.dash, nil, nil, go) else go() end
        elseif a.def.group == "squirrel" then
            if tell then notice(a.def.ja .. "は、柵の向こうの野原へ帰っていきました。") end
            local function go()
                local pts = routed(avoidBoxes(), { { a.x, a.z }, e })
                table.remove(pts, 1)
                if #pts == 0 then remove(a) return end
                runAlong(a, pts, a.def.run * 1.3, function() remove(a) end)
            end
            if a.mode == "tree" then
                flyTo(a, a.x, GROUND, a.z, 5, 0, "cling", go)
            else
                go()
            end
        else
            if tell then notice("小鳥は、野原の方へ飛んでいきました。") end
            flyTo(a, e[1], 9, e[2], a.def.fly, 2, "fly", function() remove(a) end)
        end
    end

    ------------------------------------------------------------------------
    -- カエル（2026-11-17）: 雨の間だけ、池に出てくる。池から離れない・庭の物には触らない。
    -- - 睡蓮の葉の上（mode "pad"）か、ふちの石の上（mode "edge"）に座っている。ときどき、別の葉や石へ跳ねる
    --   （カノン「蓮の葉の上に乗るといかにもな感じになって風情がある」。来たときは葉の上。そのあとも、葉を選ぶことが多い）。
    -- - 柚月が歩いて近づいても、池に跳び込まない。葉や石の上にいて、こちらを見る（2026-11-17。上の greet。
    --   その日の昼までは「近づくと跳び込んで、水から顔だけ出す」だった）。柚月がそばにいる間は、ほかの葉へ跳ねない。
    --   水の中（mode "water"）にいるのは、来たときと帰るときだけ。
    -- - 池が模様替えで動いたら、池と一緒に動く（同じ葉・同じ石の上にいる）。池が無ければ、来ない。
    -- - 時間帯が終われば、池の水の中へもぐって帰る（雨がやんでも、時間帯の終わりまではいる）。
    -- （一つの関数に置ける local に限りがあるので、動きは種類の決まり def.enter / think / leave に持たせて、do の中に閉じる）
    do
        local FROG = KINDS.amagaeru
        local STONES = 22 -- 池のふちの石の数（renderer の buildPond と同じ）
        -- 睡蓮の葉の場所（池の属性 Pads。池の真ん中から見た {x, z} の並び）
        local function pads(p)
            local list = {}
            for x, z in string.gmatch(tostring(p:GetAttribute("Pads") or ""), "(-?[%d.]+),(-?[%d.]+)") do
                -- 数字として読めない組（".." など）は捨てる（renderer の側も同じ。葉が 0 枚なら、ふちの石だけを使う）
                local nx, nz = tonumber(x), tonumber(z)
                if nx and nz then table.insert(list, { nx, nz }) end
            end
            return list
        end
        -- 池の上の点。居場所の番号 k は、0〜21 がふちの石（その向き）、22 から先が睡蓮の葉（22 が 1 枚目）。
        -- f = 1 で、石・葉の上。1 より小さければ水の中（顔だけ出る高さ）: 石なら池の真ん中へ寄った所、葉ならその葉の隣
        local function spot(p, k, f)
            local top = p.Position.Y + p.Size.Y / 2
            local lx, lz, y
            local pad = k >= STONES and pads(p)[k - STONES + 1] or nil
            if pad then
                lx, lz, y = pad[1], pad[2], top + 0.05
                if f < 1 then
                    -- 葉の隣（池の真ん中の側へ 0.95。葉が真ん中に近ければ、横へ）
                    local len = math.sqrt(lx * lx + lz * lz)
                    if len > 1.2 then
                        lx, lz = lx - lx / len * 0.95, lz - lz / len * 0.95
                    else
                        lx = lx + 0.95
                    end
                end
            else
                local ang = ((k % STONES) / STONES) * math.pi * 2
                lx, lz, y = math.cos(ang) * (p.Size.X / 2 + 0.2) * f, math.sin(ang) * (p.Size.Z / 2 + 0.2) * f, top + 0.3
            end
            if f < 1 then y = top - FROG.size.Y * 0.55 end
            local rv, lv = p.CFrame.RightVector, p.CFrame.LookVector
            return p.Position.X + rv.X * lx - lv.X * lz, y, p.Position.Z + rv.Z * lx - lv.Z * lz
        end
        -- 上がる（mode "edge": 葉か石の上）か、水の中（"water"）へ跳ねる。k を渡さなければ、居場所を選ぶ
        -- （10 回に 7 回は睡蓮の葉。awayX を渡すと、選んだ中で、そこからいちばん遠い所）
        local function hopTo(a, p, mode, k, awayX, awayZ)
            if not k then
                local n = #pads(p)
                local bd = -1
                for _ = 1, 4 do
                    local c = math.floor(a.r() * STONES) % STONES
                    if n > 0 and a.r() < 0.7 then c = STONES + math.floor(a.r() * n) % n end
                    local x, _, z = spot(p, c, 1)
                    local d = awayX and dist2(x, z, awayX, awayZ) or a.r()
                    if d > bd then k, bd = c, d end
                end
            end
            a.stone = k
            -- 行き先の決め方を覚えておく（跳んでいる間に池が動かされたら、think が行き先を池と一緒に動かす）
            a.hopF, a.hopDy = mode == "water" and 0.45 or 1, 0
            local x, y, z = spot(p, k, a.hopF)
            local on = (k >= STONES and pads(p)[k - STONES + 1]) and "pad" or "edge"
            flyTo(a, x, y, z, 3.5, mode == "water" and 0.6 or 0.45, "sit", function() settle(a, mode == "water" and "water" or on) end)
        end
        FROG.enter = function(a)
            local p = findWorkspaceChild("Pond")
            if not p then
                remove(a)
                return
            end
            -- 来たときは、睡蓮の葉の上（葉の無い池なら、ふちの石）
            local n = #pads(p)
            a.stone = n > 0 and (STONES + math.floor(a.r() * n) % n) or (math.floor(a.r() * STONES) % STONES)
            a.x, a.y, a.z = spot(p, a.stone, 0.45)
            a.mode, a.pose = "water", "sit"
            place(a)
            hopTo(a, p, "edge", a.stone)
        end
        FROG.leave = function(a, tell)
            local p = findWorkspaceChild("Pond")
            if not p then
                remove(a)
                return
            end
            if tell then notice(a.def.ja .. "は、池の水の中へ帰っていきました。") end
            a.hopF, a.hopDy = 0.3, -0.6
            local x, y, z = spot(p, a.stone or 0, a.hopF)
            flyTo(a, x, y + a.hopDy, z, 3.5, a.mode ~= "water" and 0.5 or 0, "sit", function() remove(a) end)
        end
        FROG.think = function(a, now)
            local p = findWorkspaceChild("Pond")
            -- 跳んでいる間・帰る途中に池が動かされたら、行き先も池と一緒に動かす（古い場所へ着かないように。Codex 1 巡目）
            if p and a.flight and a.hopF then
                local x, y, z = spot(p, a.stone or 0, a.hopF)
                a.flight.x1, a.flight.y1, a.flight.z1 = x, y + (a.hopDy or 0), z
            end
            if a.leaving then return end
            local _, hrp = outsidePlayer()
            if os.time() >= a.untilT or not p then
                leave(a, hrp ~= nil)
                return
            end
            if a.path ~= nil or a.flight ~= nil then return end
            -- 池が動かされていたら、同じ葉・同じ石の上のまま、池と一緒に動く
            a.x, a.y, a.z = spot(p, a.stone or 0, a.mode ~= "water" and 1 or 0.45)
            if not hrp then
                a.wary, a.greeted = false, false
                a.lastPX, a.lastPZ, a.wasSitting = nil, nil, nil
                if a.mode == "water" then
                    hopTo(a, p, "edge")
                    return
                end
                describe(a)
                place(a)
                if now >= a.nextWander then
                    if a.r() < 0.5 then
                        hopTo(a, p, "edge")
                    else
                        a.yaw = a.r() * 6.28
                        a.nextWander = now + 6 + a.r() * 14
                        place(a)
                    end
                end
                return
            end
            local px, pz = hrp.Position.X, hrp.Position.Z
            local d = dist2(a.x, a.z, px, pz)
            -- 会った日を数える（同じ庭に一緒にいた日。1 日に 1 回）
            if d < 30 then meet(a.kind) end
            local sitting = (hrp:GetAttribute("Sitting") or "") ~= ""
            -- 「歩いて近づいた」の見方は、ほかの動物と同じ（柚月が動いた分だけ）
            local approaching = false
            if a.lastPX ~= nil and a.wasSitting == sitting then
                local closer = dist2(a.x, a.z, a.lastPX, a.lastPZ) - d
                approaching = closer > 0.03 and closer > dist2(px, pz, a.lastPX, a.lastPZ) * 0.5
            end
            a.lastPX, a.lastPZ, a.wasSitting = px, pz, sitting
            if a.mode == "water" then
                hopTo(a, p, "edge", nil, px, pz) -- 来たばかり: 葉か石の上へ上がる
                return
            end
            -- 歩いて近づいてきたら、跳び込まずに、その場でこちらを見る（知らせは、近づくたびに 1 回）
            if d > a.awareR + 3 then a.greeted = false end
            if not sitting and d < a.awareR and approaching and not a.greeted then
                greet(a, a.mode, a.def.ja .. "が、" .. (a.mode == "pad" and "睡蓮の葉の上" or "池のふち") .. "から、こちらを見ています。")
            end
            a.wary = d < a.awareR + 3
            if a.wary then face(a, px, pz) end
            describe(a)
            place(a)
            if not a.wary and now >= a.nextWander then
                if a.r() < 0.5 then
                    hopTo(a, p, "edge", nil, px, pz)
                else
                    a.yaw = a.r() * 6.28
                    a.nextWander = now + 6 + a.r() * 14
                    place(a)
                end
            end
        end
    end

    local function spawn(kind, untilT, seed, index)
        local def = KINDS[kind]
        if not def then return nil end
        local part = Instance.new("Part")
        part.Name = nextName(def.prefix)
        part.Size = def.size
        part.Anchored = true
        part.CanCollide = false
        part.CanQuery = false
        part.CanTouch = false
        part:SetAttribute("RenderRole", "Animal")
        part:SetAttribute("Kind", kind)
        local r = prng(seed .. ":" .. index)
        local a = { part = part, kind = kind, def = def, r = r, untilT = untilT, mode = "ground", pose = "stand", yaw = r() * 6.28,
            awareR = def.aware, nextThink = 0, nextWander = 0 }
        local _, hrp = outsidePlayer()
        local px, pz = hrp and hrp.Position.X, hrp and hrp.Position.Z
        local first
        if def.group == "fox" then
            first = fieldSpot(r, px, pz, def.aware + 3) or { 0, -31 }
        else
            first = (def.group == "squirrel" and treeSpot(r, px, pz, def.aware + 3)) or lawnSpot(r, px, pz, def.aware + 3) or { 0, -12 }
        end
        local e = edgePoint(r)
        a.x, a.z, a.y = e[1], e[2], GROUND
        animals[part] = a
        place(a)
        part.Parent = Workspace
        if def.enter then
            def.enter(a) -- 型の中に来方を持つ種類（カエル: 池から出てくる）
            if animals[part] then describe(a) end
            return a
        end
        if def.group == "fox" then
            a.mode = "field"
            local pts = fieldPath(a, first)
            if #pts == 0 then settle(a, "field") else runAlong(a, pts, def.run * 1.4, function() settle(a, "field") end) end
        elseif def.group == "squirrel" then
            goGround(a, first, def.run)
        else
            a.y = 8
            flyTo(a, first[1], GROUND, first[2], def.fly, 0.5, "fly", function() settle(a, "ground") end)
        end
        describe(a)
        return a
    end

    -- 餌台（「餌台とひまわりの種」の節）: 上に種が置いてあれば、リスとシジュウカラが食べに行く。
    -- 動物が触るのは餌台の上の種だけ。食べ終えた種は snowHooks.feeder.eat が消す（餌台の上に無い種は消さない）
    local function tableSeed()
        local f = snowHooks.feeder
        if not f then return nil, nil end
        local list = f.edible() -- 重ねた種は上から食べる（上に物が載っている種は数えない）
        return list[1], f.table()
    end

    -- 餌台へ行く。行くことにしたら true（種が無い・食べない動物・もう十分食べた・席がふさがっている、なら false）
    local function goTable(a, px, pz, calm)
        if not a.def.eatMax or (a.ate or 0) >= a.def.eatMax then return false end
        local seed, t = tableSeed()
        if not seed or not t then return false end
        local taken = 0
        for _, b in pairs(animals) do
            if b ~= a and (b.mode == "table" or b.toTable) then taken = taken + 1 end
        end
        if taken >= (a.def.group == "bird" and 2 or 1) then return false end
        -- 柚月が餌台のすぐそばに立っている間は、行かない（腰かけて落ち着いていれば、行く）
        if px and not calm and dist2(t.Position.X, t.Position.Z, px, pz) < a.awareR then return false end
        local top = t.Position.Y + t.Size.Y / 2
        local tx, tz = t.Position.X, t.Position.Z + 0.3
        if a.def.group == "bird" then tx = tx + (taken == 0 and -0.35 or 0.35) end
        a.toTable = true
        a.wary, a.close = false, false
        local function arrive()
            a.toTable = nil
            -- 向かっている間に、餌台が動かされた・種が持っていかれた: 食べ始めず、その場から地面へ降りる（知らせも出さない）
            local seedNow, tNow = tableSeed()
            if not seedNow or not tNow or dist2(tNow.Position.X, tNow.Position.Z, t.Position.X, t.Position.Z) > 0.05
                or dist2(tx, tz, tNow.Position.X, tNow.Position.Z + 0.3) > 0.8 then
                a.mode = "ground"
                flyTo(a, a.x, GROUND, a.z, 6, 0, a.def.group == "squirrel" and "run" or "fly", function() settle(a, "ground") end)
                return
            end
            a.mode = "table"
            a.path, a.flight, a.onArrive = nil, nil, nil
            a.x, a.z, a.y = tx, tz, top
            a.pose = a.def.group == "squirrel" and "sit" or "stand"
            a.eatUntil = os.clock() + EAT_SECONDS + a.r() * 15
            face(a, t.Position.X, t.Position.Z - 0.3)
            describe(a)
            place(a)
            local _, hrpNow = outsidePlayer()
            if hrpNow then
                notice(a.def.group == "squirrel" and (a.def.ja .. "が、餌台に上がって、ひまわりの種を食べ始めました。")
                    or "小鳥が、餌台に降りて、ひまわりの種をついばみ始めました。")
            end
        end
        if a.def.group == "squirrel" then
            local function hop() flyTo(a, tx, top, tz, 6, 0.7, "run", arrive) end
            local function fromGround()
                local len = math.max(0.01, dist2(a.x, a.z, tx, tz))
                local pts = routed(avoidBoxes(), { { a.x, a.z }, { tx + (a.x - tx) / len * 1.5, tz + (a.z - tz) / len * 1.5 } })
                table.remove(pts, 1)
                if len <= 1.6 or #pts == 0 then hop() else runAlong(a, pts, a.def.run, hop) end
            end
            if a.mode == "tree" then
                flyTo(a, a.x, GROUND, a.z, 5, 0, "cling", fromGround)
            else
                fromGround()
            end
        else
            flyTo(a, tx, top, tz, a.def.fly, 1.2, "fly", arrive)
        end
        return true
    end

    -- 餌台の上にいる間: 食べ終えたら種がひとつ減り、餌台から降りる（種が先に無くなったときも降りる）
    local function tableTick(a, now, hrp)
        local seed, t = tableSeed()
        -- 食べている間に餌台が動かされたら、食べ終えたことにしない（動かした先の種を消さない）で、降りる
        local here = t ~= nil and dist2(a.x, a.z, t.Position.X, t.Position.Z) <= 1.0
        if here and seed and now < (a.eatUntil or 0) then return end
        if here and seed and snowHooks.feeder.eat(seed) then
            a.ate = (a.ate or 0) + 1
            if hrp then
                notice(a.def.group == "squirrel" and (a.def.ja .. "が、ひまわりの種を食べ終えました。") or "小鳥が、ひまわりの種を食べ終えました。")
            end
        end
        local px, pz = hrp and hrp.Position.X or nil, hrp and hrp.Position.Z or nil
        -- 柚月がそばにいる間は、遠くへ行かずに、餌台のすぐ脇へ降りる（そばで見た絵に、写っているように）
        local q
        if px and dist2(a.x, a.z, px, pz) < a.awareR + 4 then
            local x0, x1 = math.max(-17, a.x - 2.5), math.min(17, a.x + 2.5)
            local z0, z1 = math.max(-21, a.z - 2.5), math.min(6, a.z + 2.5)
            if x0 < x1 and z0 < z1 then q = freePoint(avoidBoxes(), a.r, x0, x1, z0, z1) end
            -- 空いた所が見つからなくても、遠くへは行かない（Codex 1 巡目）: 餌台のすぐ脇へ降りる
            q = q or { a.x + 1.5, a.z - 1.5 }
        end
        q = q or lawnSpot(a.r, px, pz, a.awareR + 3) or { a.x + 2, a.z - 2 }
        a.mode = "ground"
        if a.def.group == "squirrel" then
            -- 餌台から、行き先の側へ跳び降りてから走る
            local len = math.max(0.01, dist2(a.x, a.z, q[1], q[2]))
            flyTo(a, a.x + (q[1] - a.x) / len * 1.5, GROUND, a.z + (q[2] - a.z) / len * 1.5, 6, 0.5, "run", function()
                goGround(a, q, a.def.run)
            end)
        else
            flyTo(a, q[1], GROUND, q[2], a.def.fly, 1.0, "fly", function() settle(a, "ground") end)
        end
    end

    -- ひまわりの頭（「こぼれた種のひまわり」の節の「頭の種を、小鳥が食べに来る」）: 種のできた頭・枯れた頭に種が残っていれば、
    -- 種を食べる小鳥がとまって、ついばむ。小鳥が触るのは頭の種だけ（株は動かさない）。食べた分は fruitHooks.headPeck が数える。
    -- （この節は、一つの関数に置ける local に限りがあるので、関数は snowHooks.heads に載せる）
    snowHooks.heads = {}
    -- ほかの小鳥が使っていない頭をひとつ（無ければ nil）
    snowHooks.heads.free = function(a)
        if not fruitHooks.seedHeads then return nil end
        local taken = {}
        for _, b in pairs(animals) do
            if b ~= a and b.headPart and not b.leaving then taken[b.headPart] = true end
        end
        local free = {}
        for _, part in ipairs(fruitHooks.seedHeads()) do
            if not taken[part] then table.insert(free, part) end
        end
        if #free == 0 then return nil end
        return free[1 + math.floor(a.r() * #free) % #free]
    end
    -- 頭へ行く。行くことにしたら true（小鳥でない・食べない鳥・もう十分食べた・空いた頭が無い、なら false）
    snowHooks.heads.go = function(a, px, pz, calm)
        if a.def.group ~= "bird" or not a.def.eatMax or (a.ate or 0) >= a.def.eatMax then return false end
        local part = snowHooks.heads.free(a)
        if not part then return false end
        local sx, sz = part.Position.X, part.Position.Z
        -- 柚月がその株のすぐそばに立っている間は、行かない（腰かけて落ち着いていれば、行く）
        if px and not calm and dist2(sx, sz, px, pz) < a.awareR then return false end
        local hx, top, hz = fruitHooks.headPerch(part)
        a.headPart = part
        a.wary, a.close = false, false
        flyTo(a, hx, top, hz, a.def.fly, 1.2, "fly", function()
            -- 向かっている間に、株が動かされた・無くなった・種が無くなった: とまらずに、地面へ降りる（知らせも出さない）
            local ok = false
            if part.Parent ~= nil and dist2(part.Position.X, part.Position.Z, sx, sz) <= 0.05 then
                for _, p in ipairs(fruitHooks.seedHeads()) do
                    if p == part then ok = true end
                end
            end
            if not ok then
                a.headPart = nil
                a.mode = "ground"
                flyTo(a, a.x, GROUND, a.z, 6, 0, "fly", function() settle(a, "ground") end)
                return
            end
            a.mode = "head"
            a.headAt = { sx, sz } -- とまったときの、株の場所
            a.path, a.flight, a.onArrive = nil, nil, nil
            a.x, a.z, a.y = hx, hz, top
            a.pose = "stand"
            a.eatUntil = os.clock() + EAT_SECONDS + a.r() * 15
            describe(a)
            place(a)
            local _, hrpNow = outsidePlayer()
            if hrpNow then
                notice("小鳥が、ひまわりの頭にとまって、種をついばみ始めました。")
            end
        end)
        return true
    end
    -- とまっている頭が、まだそこにあるか（株が動かされた・無くなったら false。とまったときの株の場所と比べる）
    snowHooks.heads.here = function(a)
        local part, at = a.headPart, a.headAt
        return part ~= nil and at ~= nil and part.Parent ~= nil and dist2(part.Position.X, part.Position.Z, at[1], at[2]) <= 0.05
    end
    -- 頭にとまっている間: 食べ終えたら頭の種がひと口分減り、頭から降りる（株が動かされた・無くなったときも降りる）
    snowHooks.heads.tick = function(a, now, hrp)
        local part = a.headPart
        local here = snowHooks.heads.here(a)
        if here and now < (a.eatUntil or 0) then return end
        if here and fruitHooks.headPeck(part) then
            a.ate = (a.ate or 0) + 1
            if hrp then notice("小鳥が、ひまわりの種を食べ終えました。") end
        end
        a.headPart, a.headAt = nil, nil
        local px, pz = hrp and hrp.Position.X or nil, hrp and hrp.Position.Z or nil
        -- 柚月がそばにいる間は、遠くへ行かずに、株のすぐ脇へ降りる（餌台のときと同じ）
        local q
        if px and dist2(a.x, a.z, px, pz) < a.awareR + 4 then
            local x0, x1 = math.max(-17, a.x - 2.5), math.min(17, a.x + 2.5)
            local z0, z1 = math.max(-21, a.z - 2.5), math.min(6, a.z + 2.5)
            if x0 < x1 and z0 < z1 then q = freePoint(avoidBoxes(), a.r, x0, x1, z0, z1) end
            q = q or { a.x + 1.5, a.z - 1.5 }
        end
        q = q or lawnSpot(a.r, px, pz, a.awareR + 3) or { a.x + 2, a.z - 2 }
        a.mode = "ground"
        flyTo(a, q[1], GROUND, q[2], a.def.fly, 1.0, "fly", function() settle(a, "ground") end)
    end

    -- 次の居場所へ移る（リスと小鳥）。px・pz（柚月のいる所）を渡すと、そこから少し離れた所を選ぶ。
    -- - 餌台に種があれば、食べに行く。
    -- - リスは、木の根もとにいれば、ときどきその幹に上がる。小鳥は、ときどき柵の上へ飛ぶ。
    local function roam(a, px, pz)
        if goTable(a, px, pz, false) then return end
        if snowHooks.heads.go(a, px, pz, false) then return end
        local g = a.def.group
        if g == "squirrel" and a.mode == "ground" and a.r() < 0.4 and climb(a) then return end
        if g == "bird" and a.mode == "ground" and a.r() < 0.35 then
            local post = postSpot(a.r, px, pz, a.awareR + 4)
            if post then
                flyTo(a, post.Position.X, POST_TOP, post.Position.Z, a.def.fly, 1.4, "fly", function() settle(a, "post") end)
                return
            end
        end
        toGround(a, (g == "squirrel" and a.r() < 0.5 and treeSpot(a.r, px, pz, a.awareR + 3)) or lawnSpot(a.r, px, pz, a.awareR + 3))
    end

    local function think(a, now)
        if a.leaving then return end
        if os.time() >= a.untilT then
            local _, hrpNow = outsidePlayer()
            leave(a, hrpNow ~= nil)
            return
        end
        local player, hrp = outsidePlayer()
        local busy = a.path ~= nil or a.flight ~= nil
        -- ひまわりの頭にとまっている間に、株が動かされた・無くなった: ほかの事より先に降りる（「頭にとまって」と知らせないように。Codex 1 巡目）
        if not busy and a.mode == "head" and not snowHooks.heads.here(a) then
            snowHooks.heads.tick(a, now, hrp)
            return
        end
        if not hrp then
            a.sitSince, a.close, a.wary, a.greeted = nil, false, false, false
            a.lastPX, a.lastPZ, a.wasSitting = nil, nil, nil
            if not busy and a.mode == "table" then
                tableTick(a, now, nil)
            elseif not busy and a.mode == "head" then
                snowHooks.heads.tick(a, now, nil)
            elseif not busy and now >= a.nextWander then
                roam(a, nil, nil)
            end
            return
        end
        local px, pz = hrp.Position.X, hrp.Position.Z
        local d = dist2(a.x, a.z, px, pz)
        local g = a.def.group
        local fam = familiar[a.kind] or 0
        local nearD = math.max(a.def.nearMin, a.def.near - 0.3 * fam)
        -- 会った日を数える（同じ庭に一緒にいた日。1 日に 1 回。種類ごと）
        if d < 30 then meet(a.kind) end
        local sitting = (hrp:GetAttribute("Sitting") or "") ~= ""
        if sitting then a.sitSince = a.sitSince or now else a.sitSince = nil end
        local calm = a.sitSince ~= nil and now - a.sitSince >= SIT_CALM_SECONDS
        local up = a.mode == "tree" or a.mode == "post"
        -- 歩いて近づいてきたら、離れずに、その場でこちらを見る（上の greet。知らせは、近づくたびに 1 回）。
        -- 「近づいた」は柚月が動いた分だけで見る: 動物のほうが柚月のそばを通って距離が縮んでも、近づいたとは数えない。
        -- 腰かける・立ち上がるで体の位置が少し変わるのも、歩いたとは数えない
        -- （立ち上がったその回に歩き始めた分も数えない。歩き続ければ、次の回＝0.25 秒後から数える）
        local approaching = false
        if a.lastPX ~= nil and a.wasSitting == sitting then
            -- 縮んだ距離が、歩いた道のりの半分より大きいときだけ（動物のほうへ向かって歩いた）。
            -- ベンチを回り込む・横へよけるなどで少し近づいただけなら、数えない
            local closer = dist2(a.x, a.z, a.lastPX, a.lastPZ) - d
            approaching = closer > 0.03 and closer > dist2(px, pz, a.lastPX, a.lastPZ) * 0.5
        end
        a.lastPX, a.lastPZ, a.wasSitting = px, pz, sitting
        if d > a.awareR + 4 then a.greeted = false end
        if not sitting and d < a.awareR and approaching and (a.path or not a.greeted) and a.flight == nil and not a.toTable then
            local text
            if a.greeted then
                text = nil -- もう知らせた: 止まるだけ
            elseif a.mode == "table" then
                text = g == "squirrel" and (a.def.ja .. "は、餌台の上で、ひまわりの種を食べています。") or "小鳥は、餌台の上で、ひまわりの種をついばんでいます。"
            elseif a.mode == "head" then
                text = "小鳥は、ひまわりの頭にとまって、種をついばんでいます。"
            elseif a.mode == "tree" and not a.path then
                text = a.def.ja .. "が、" .. (a.treeName or "木") .. " の幹につかまって、こちらを見ています。"
            elseif a.mode == "post" then
                text = "小鳥が、柵の上にとまって、こちらを見ています。"
            elseif g == "squirrel" then
                text = a.def.ja .. "が、後ろ足で立って、こちらを見ています。"
            else
                text = "小鳥が、芝生の上で、こちらを見ています。"
            end
            greet(a, "ground", text) -- 走っている途中（地面の上）なら、その場で止まる
            busy = a.path ~= nil or a.flight ~= nil
        end
        if busy then return end
        if a.mode == "table" then
            tableTick(a, now, hrp)
            return
        end
        if a.mode == "head" then
            snowHooks.heads.tick(a, now, hrp)
            return
        end
        if up then
            a.wary = d < a.awareR + 4
            if calm and goTable(a, px, pz, true) then
                return -- 柚月が腰かけて落ち着いていて、餌台に種があれば、先に食べに行く
            elseif calm and snowHooks.heads.go(a, px, pz, true) then
                return -- ひまわりの頭に種が残っていれば、そちらへ
            elseif calm then
                local len = math.max(0.01, d)
                a.close = true
                notice(g == "squirrel" and (a.def.ja .. "が、すぐそばまで寄ってきました。") or "小鳥が、すぐそばの芝生に降りてきました。")
                toGround(a, { px + (a.x - px) / len * nearD, pz + (a.z - pz) / len * nearD })
            else
                -- 柚月がそばにいる間は、幹・柵の上にいたまま、こちらを見ている（降りて別の所へ行かない）
                if a.wary then face(a, px, pz) end
                describe(a)
                place(a)
                if not a.wary and now >= a.nextWander then roam(a, px, pz) end
            end
            return
        end
        -- 地面にいる
        if calm and not a.close and goTable(a, px, pz, true) then return end
        if calm and not a.close and snowHooks.heads.go(a, px, pz, true) then return end
        if calm and not a.close and d > nearD + 0.8 then
            local len = math.max(0.01, d)
            a.close = true
            notice(g == "squirrel" and (a.def.ja .. "が、すぐそばまで寄ってきました。") or "小鳥が、すぐそばの芝生に降りてきました。")
            goGround(a, { px + (a.x - px) / len * nearD, pz + (a.z - pz) / len * nearD }, a.def.run)
            return
        end
        if not calm then a.close = false end
        local wary = d < a.awareR + 4
        a.wary = wary
        if wary or a.close then face(a, px, pz) end
        a.pose = g == "squirrel" and ((wary or a.close) and "sit" or "run") or "stand"
        describe(a)
        place(a)
        if not wary and not a.close and now >= a.nextWander then roam(a, px, pz) end
    end

    local function thinkFox(a, now)
        if a.leaving then return end
        if os.time() >= a.untilT then
            local _, hrpNow = outsidePlayer()
            leave(a, hrpNow ~= nil)
            return
        end
        local _, hrp = outsidePlayer()
        local busy = a.path ~= nil or a.flight ~= nil
        -- 野原の別の所へ歩く（庭の中にいたら、まず野原へ戻る）
        local function wander(px, pz)
            if a.mode == "ground" then
                foxOut(a, a.def.run, px, pz, function() settle(a, "field") end)
                return
            end
            local q = fieldSpot(a.r, px, pz, a.awareR + 1)
            if not q then
                a.nextWander = now + 3
                return
            end
            local pts = fieldPath(a, q)
            if #pts == 0 then settle(a, "field") return end
            runAlong(a, pts, a.def.run, function() settle(a, "field") end)
        end
        if not hrp then
            a.sitSince, a.close, a.wary, a.greeted = nil, false, false, false
            a.lastPX, a.lastPZ, a.wasSitting = nil, nil, nil
            if busy then return end
            a.pose = "run"
            describe(a)
            place(a)
            if a.mode == "ground" or now >= a.nextWander then wander(nil, nil) end
            return
        end
        local px, pz = hrp.Position.X, hrp.Position.Z
        local d = dist2(a.x, a.z, px, pz)
        -- 会った日を数える（柚月が庭に出ているときに、野原に来ていた日。1 日に 1 回。種類ごと）
        local fam = meet(a.kind)
        local nearD = math.max(a.def.nearMin, a.def.near - 0.3 * fam)
        local sitting = (hrp:GetAttribute("Sitting") or "") ~= ""
        if sitting then a.sitSince = a.sitSince or now else a.sitSince = nil end
        local calm = a.sitSince ~= nil and now - a.sitSince >= SIT_CALM_SECONDS
        -- 「歩いて近づいた」の見方は、リスや小鳥と同じ（柚月が動いた分だけ）
        local approaching = false
        if a.lastPX ~= nil and a.wasSitting == sitting then
            -- 縮んだ距離が、歩いた道のりの半分より大きいときだけ（動物のほうへ向かって歩いた）。
            -- ベンチを回り込む・横へよけるなどで少し近づいただけなら、数えない
            local closer = dist2(a.x, a.z, a.lastPX, a.lastPZ) - d
            approaching = closer > 0.03 and closer > dist2(px, pz, a.lastPX, a.lastPZ) * 0.5
        end
        a.lastPX, a.lastPZ, a.wasSitting = px, pz, sitting
        -- 歩いて近づいてきたら、離れずに、立ち止まってこちらを見る（上の greet。知らせは、近づくたびに 1 回）。
        -- 柵を跳び越えている途中（a.flight）は、降りてから。
        -- キツネの型は、リスや小鳥より遠くから気づく（watchR）。野原を歩いている途中でも、ここで立ち止まる
        -- （歩き続けると、柚月が着いたときには、もう野原の別の所にいる。試しの庭で確かめた）
        local watchR = a.awareR + 8
        if d > watchR + 4 then a.greeted = false end
        if not sitting and d < watchR and approaching and (a.path or not a.greeted) and a.flight == nil then
            local inside = inYard(a.x, a.z)
            -- もう知らせたあと（a.greeted）は、止まるだけ
            greet(a, inside and "ground" or "field", not a.greeted
                and (a.def.ja .. (inside and "が、芝生に立って、こちらを見ています。" or "が、柵の外の野原に立ち止まって、こちらを見ています。")) or nil)
            busy = a.path ~= nil or a.flight ~= nil
        end
        if busy then return end
        if calm then
            if not a.close then
                a.close, a.closeAt = true, nil
                local g = fenceGate(px, pz, a.def.gap or 1.6)
                -- もう別の動物が寄ってきているときは、柵に沿って横へずらす（同じ所に重ならないように。2026-11-17）。
                -- 1 匹だけのときは、前と同じ所。ずらした先が柵の端を越えるなら、逆の側へ
                local shift = 0
                for _, b in pairs(animals) do
                    if b ~= a and b.def.group == "fox" and b.close then shift = shift + 3 end
                end
                if shift > 0 then
                    if g.out[1] == g.at[1] then -- 南の柵: 東西へ
                        if g.at[1] + shift > YARD.x1 - 1.5 then shift = -shift end
                        g.at[1], g.out[1], g.inn[1] = g.at[1] + shift, g.out[1] + shift, g.inn[1] + shift
                    else -- 東西の柵: 南北へ（まず南へ）
                        if g.at[2] - shift < YARD.z0 + 1.5 then shift = -shift end
                        g.at[2], g.out[2], g.inn[2] = g.at[2] - shift, g.out[2] - shift, g.inn[2] - shift
                    end
                    g = clearGate(g)
                end
                if not inYard(px, pz) then
                    -- 柚月が柵の外（野原）で腰かけている: 柵は越えずに、野原の中を近くまで歩いて来る
                    a.closeAt = "field"
                    local keep = fam >= FOX_IN_DAYS and nearD or math.max(nearD, 8)
                    -- 野原に出たあとの、いまいる所から見て決める（庭の中から出ると、柚月との距離が変わる）
                    local function go()
                        a.mode = "field"
                        local dd = dist2(a.x, a.z, px, pz)
                        if dd <= keep + 1.5 then -- もう近くにいる: 歩かず、知らせも出さず、その場で座る
                            settle(a, "field")
                            return
                        end
                        notice(a.def.ja .. "が、近くまで寄ってきました。")
                        -- 行き先は、いまいる所から柚月へ向かう線の上の、柚月から keep 手前
                        local t = { px + (a.x - px) / dd * keep, math.min(pz + (a.z - pz) / dd * keep, 4) }
                        local pts = fieldPath(a, t)
                        if #pts == 0 then settle(a, "field") else runAlong(a, pts, a.def.run * 1.4, function() settle(a, "field") end) end
                    end
                    -- 庭の中にいたら、近くても必ず野原へ出る（柚月が柵の外にいる間は、庭の中に残らない）
                    if inYard(a.x, a.z) then
                        foxOut(a, a.def.run * 1.4, nil, nil, go)
                    elseif d > keep + 1.5 then
                        go()
                    end
                elseif fam >= FOX_IN_DAYS and not a.def.stayOut then
                    -- 柵から柚月へ向かう線の上の、柚月から nearD 手前まで
                    local len = dist2(g.inn[1], g.inn[2], px, pz)
                    local t = len > nearD and { px + (g.inn[1] - px) / len * nearD, pz + (g.inn[2] - pz) / len * nearD } or g.inn
                    -- そこが物置や花壇などの中なら、柚月からの近さは同じまま、まわりの空いた所へずらす
                    local boxes = avoidBoxes()
                    if insideAny(boxes, t[1], t[2]) then
                        local a0, near = math.atan2(t[2] - pz, t[1] - px), math.min(len, nearD)
                        for n = 1, 24 do
                            local w = a0 + math.floor((n + 1) / 2) * (n % 2 == 0 and -1 or 1) * math.pi / 12
                            local q = { px + math.cos(w) * near, pz + math.sin(w) * near }
                            if inYard(q[1], q[2]) and not insideAny(boxes, q[1], q[2]) then
                                t = q
                                break
                            end
                        end
                        if insideAny(boxes, t[1], t[2]) then t = g.inn end -- どこも空いていなければ、柵の内側で座る
                    end
                    if inYard(a.x, a.z) then
                        a.mode = "ground"
                        -- もう庭の中にいる（柚月が腰かけ直した）: 離れていたときだけ知らせる
                        if dist2(a.x, a.z, t[1], t[2]) > 1.5 then notice(a.def.ja .. "が、すぐそばまで寄ってきました。") end
                        goGround(a, t, a.def.run)
                    else
                        notice(a.def.ja .. "が、柵を跳び越えて、そばまで寄ってきました。")
                        local function hop()
                            flyTo(a, g.inn[1], GROUND, g.inn[2], 7, 1.4, "run", function()
                                a.mode = "ground"
                                goGround(a, t, a.def.run)
                            end)
                        end
                        local pts = fieldPath(a, g.out)
                        if #pts == 0 then hop() else runAlong(a, pts, a.def.run * 1.4, hop) end
                    end
                else
                    -- もう柵のすぐ外にいるときは、同じ知らせを重ねない
                    if dist2(a.x, a.z, g.out[1], g.out[2]) > 1.5 then notice(a.def.ja .. "が、柵のすぐ外まで寄ってきました。") end
                    local pts = fieldPath(a, g.out)
                    if #pts == 0 then settle(a, "field") else runAlong(a, pts, a.def.run * 1.4, function() settle(a, "field") end) end
                end
                if a.path == nil and a.flight == nil then -- その場で座り直す: すぐ柚月のほうを向く
                    face(a, px, pz)
                    if a.def.stands then a.yaw = a.yaw + (a.def.headTurn or 0) end -- 立ったままの形は、顔が横を向いている分だけ体を斜めに
                    a.pose = "sit"
                    describe(a)
                    place(a)
                end
                return
            end
            face(a, px, pz)
            if a.def.stands then a.yaw = a.yaw + (a.def.headTurn or 0) end
            a.pose = "sit"
            describe(a)
            place(a)
            return
        end
        -- 落ち着いていない間（立っている・歩いている・腰かけたばかり）
        if a.close then
            a.close = false
            a.nextWander = now + 8 + a.r() * 8 -- 柚月が立ち上がっても、すぐには歩き出さない
        end
        a.wary = d < watchR
        if a.wary then
            face(a, px, pz)
            a.yaw = a.yaw + (a.def.headTurn or 0)
        end
        a.pose = "run"
        describe(a)
        place(a)
        -- 柚月がそばにいる間（こちらを見ている間）は、歩き出さない（そばで見た絵に、写っているように）。
        -- 柚月が腰かけている間も、歩き出さない（落ち着くまでの 12 秒の間に、野原へ戻ってしまわないように）
        if not a.wary and not sitting and now >= a.nextWander then wander(px, pz) end
    end

    local function move(a, dt)
        if a.flight then
            local f = a.flight
            f.t = f.t + dt
            local u = math.min(1, f.t / f.dur)
            a.x = f.x0 + (f.x1 - f.x0) * u
            a.z = f.z0 + (f.z1 - f.z0) * u
            a.y = f.y0 + (f.y1 - f.y0) * u + f.peak * 4 * u * (1 - u)
            place(a)
            if u >= 1 then
                a.flight = nil
                local cb = a.onArrive
                a.onArrive = nil
                if cb then cb() end
            end
        elseif a.path then
            local left = a.speed * dt
            while left > 0 and a.path and a.path[a.pathI] do
                local q = a.path[a.pathI]
                local d = dist2(a.x, a.z, q[1], q[2])
                if d <= left then
                    if d > 0.01 then face(a, q[1], q[2]) end
                    a.x, a.z = q[1], q[2]
                    left = left - d
                    a.hop = (a.hop or 0) + d
                    a.pathI = a.pathI + 1
                else
                    face(a, q[1], q[2])
                    a.x = a.x + (q[1] - a.x) / d * left
                    a.z = a.z + (q[2] - a.z) / d * left
                    a.hop = (a.hop or 0) + left
                    left = 0
                end
            end
            a.y = GROUND + math.abs(math.sin((a.hop or 0) / a.def.hopLen * math.pi)) * a.def.hopH
            place(a)
            if not a.path[a.pathI] then
                a.path = nil
                a.y = GROUND
                local cb = a.onArrive
                a.onArrive = nil
                if cb then cb() end
            end
        end
    end

    local errorSaid = false
    RunService.Heartbeat:Connect(function(dt)
        if next(animals) == nil then return end
        local now = os.clock()
        for _, a in pairs(animals) do
            local ok, err = pcall(function()
                move(a, math.min(dt or 0.016, 0.1))
                if now >= a.nextThink then
                    a.nextThink = now + 0.25
                    if a.def.think then
                        a.def.think(a, now)
                    elseif a.def.group == "fox" then
                        thinkFox(a, now)
                    else
                        think(a, now)
                    end
                end
            end)
            if not ok then
                if not errorSaid then
                    errorSaid = true
                    textHooks.problem("AnimalError", tostring(err))
                end
                pcall(remove, a)
            end
        end
    end)

    local function count()
        local n = 0
        for _ in pairs(animals) do n = n + 1 end
        return n
    end

    local function come(kind, untilT, seed)
        local def = KINDS[kind]
        if not def then return 0 end
        for i = 1, def.count do spawn(kind, untilT, seed, i) end
        return def.count
    end

    -- 雨・にわか雨・雷・みぞれの間は来ない（rainOnly = true なら、雨の種類だけを見る: 雨の間だけ来る種類のため）。
    -- にわか雨（heavy_rain）は 2026-11-17 に足した（天気の道具は、にわか雨をこの名前で渡す。それまでは、にわか雨の間も来ていた）
    local function wetNow(rainOnly)
        local w = lastWeather()
        local key = w and tostring(w.key or "") or ""
        return key == "rain" or key == "heavy_rain" or key == "thunder" or (not rainOnly and key == "sleet")
    end

    ------------------------------------------------------------------------
    -- いつもいるスズメ（2026-12-19 カノン「スズメくらいは常に居てもいいんだよな…あんなんどこにでもおるだろ」）。
    -- 上の訪れ（日付で決まる時間帯に来て、帰る）とは別に、昼の間はいつも、スズメが何羽か庭にいる。
    -- - いるのは、日の出の少し前から日の入りの少しあとまで（太陽の高さが RESIDENT_SUN 度より上）。夜はいない。
    --   雨・にわか雨・雷・みぞれの間もいない（ほかの動物と同じく、上の animalStep が野原へ帰す）。やめば、また来る。
    -- - 何羽いるかは、日ごとに 2〜5 羽（日付の乱数）。
    -- - 動きは、ほかの小鳥と同じ（芝生・柵の上。柚月が腰かけて待てば寄ってくる。慣れはスズメの分だけで数える）。
    -- - 餌台の種・ひまわりの頭の種は食べない（KINDS.suzume の eatMax が nil）。
    -- - 窓の文は、ほかの動物と同じ並び（動いている物の組。2026-12-21 から。それまでは窓の文の終わりに回していた）。窓では「スズメ」と名前で書く。
    -- - 来たとき・帰るときの知らせは、ほかの訪れと同じ（来たときは無し。帰るときは、柚月が庭にいれば一言）。
    do
        local RESIDENT_KIND = "suzume"
        local RESIDENT_SUN = -4
        snowHooks.residentStep = function(now, wet)
            local up = not wet and KINDS[RESIDENT_KIND] ~= nil and skyBodies(now) > RESIDENT_SUN
            local any = false
            for _, a in pairs(animals) do
                if a.resident then
                    any = true
                    if not up and not a.leaving then
                        local _, hrpNow = outsidePlayer()
                        leave(a, hrpNow ~= nil)
                    end
                end
            end
            -- 前のスズメが帰り終えるまでは、次を呼ばない（雨がやんだ直後に、帰る途中のスズメと重ならないように）
            if not up or any then return end
            local day = dayIndexOf(now)
            local r = prng("animals:resident:" .. RESIDENT_KIND .. ":" .. day)
            local n = 2 + math.floor(r() * 4) % 4
            local seed = "animals:resident:" .. RESIDENT_KIND .. ":" .. day .. ":" .. math.floor(now)
            for i = 1, n do
                local a = spawn(RESIDENT_KIND, math.huge, seed, i)
                if a then a.resident = true end
            end
        end
    end

    -- 空と同じ間隔（10 秒）で呼ばれる: 来る時刻を迎えた訪れを始める。来ている間に雨になったら、野原へ帰す。
    -- 訪れは重なってよい（2026-11-16 カノン「別に同時に来てもいい」）。ふだんの訪れどうしは時間帯が重ならないので、
    -- 重なるのは、まれに来る種類（RARE）が同じ時間帯に当たったときだけ
    -- 写真（Photo）に撮られるとき: じっとしている動物は、こちらを向く（顔の写った一枚になるように。2026-11-17）。
    -- 走っている・飛んでいる・餌台で食べている・幹につかまっている・帰る途中の動物は、そのまま（していることは変えない）。
    -- 向きを変えるだけで、場所も、居場所の印（mode）も、変えない
    snowHooks.animalFace = function(part, x, z)
        local a = animals[part]
        if a and a.mode == "head" then return end -- ひまわりの頭で食べている間も、そのまま
        if not a or a.leaving or a.path ~= nil or a.flight ~= nil or a.mode == "table" or a.mode == "tree" then return end
        face(a, x, z)
        -- キツネの型の立ち姿は、顔だけ横へ向けた形。体をその分だけ斜めにして、顔がこちらを向くようにする（thinkFox と同じ）
        if a.def.group == "fox" and (a.pose ~= "sit" or a.def.stands) then
            a.yaw = a.yaw + (a.def.headTurn or 0)
        end
        place(a)
    end

    snowHooks.animalStep = function(now)
        if not objectsLoaded then return end
        for seed, t1 in pairs(spawned) do
            if now >= t1 then spawned[seed] = nil end
        end
        -- 雨の間: 雨の間だけ来る種類（wet）のほかは、野原へ帰す。始めるのも、雨の間だけ来る種類だけ
        local wet = wetNow()
        if wet and count() > 0 then
            local _, hrpNow = outsidePlayer()
            for _, a in pairs(animals) do
                if not a.def.wet then leave(a, hrpNow ~= nil) end
            end
        end
        snowHooks.residentStep(now, wet) -- いつもいるスズメ（夜・雨の間は帰す。昼で、いなければ呼ぶ）
        local rain = wetNow(true)
        local fedNow = snowHooks.feeder ~= nil and #snowHooks.feeder.seeds() > 0
        -- ひまわりの頭に種が残っている間も、種があるときと同じに数える（「こぼれた種のひまわり」の節）
        if not fedNow and fruitHooks.seedHeads then
            local okHeads, heads = pcall(fruitHooks.seedHeads)
            fedNow = okHeads and type(heads) == "table" and #heads > 0
        end
        for _, v in ipairs(planFor(dayIndexOf(now))) do
            local wetKind = KINDS[v.kind] ~= nil and KINDS[v.kind].wet == true
            local weatherOk = (wetKind and rain) or (not wetKind and not wet)
            if weatherOk and now >= v.t0 and now < v.t1 - 300 and spawned[v.seed] == nil and (not v.fed or fedNow) then
                spawned[v.seed] = v.t1
                come(v.kind, v.t1, v.seed)
            end
        end
    end

    -- 家の窓の文の材料: 同じ種類の動物（list。名前の順）から、文の材料（textHooks.fact）の並びを作る。どれも動いている物の組。
    -- - 呼び名は windowJa（スズメのように、誰でも知っている鳥だけ名前を持つ）か、見た目の呼び名 ja。
    -- - 鳥の数は、窓から何気なく眺めて分かる程度に（2026-12-22 カノン: 3 羽までは数、4 羽からはおおよそ。中で数えている数は変えない）。
    --   一種類なら「スズメが3羽、地面をついばんでいる」「スズメが何羽か、地面をついばんでいる」（4〜6 羽）、
    --   「スズメの小さな群れが地面をついばんでいる」（7〜10 羽）、「スズメの群れが地面をついばんでいる」（11 羽から）。
    --   種類が違う鳥を並べるとき、みんなで 3 羽までなら「スズメ2羽と、のどが桃色の小鳥1羽が地面をついばんでいる」
    --   （2026-12-22 カノン: 「3羽とのど」のように、助詞と次の言葉の境目が分かりにくくならないように）。
    --   4 羽からは種類ごとの数を書かず、「何羽かの小鳥が地面をついばんでいる。頭の黒い小鳥や、のどが桃色の小鳥が見える」。
    --   見える種類と見た目は残す。みんなが小鳥（呼び名が「〜小鳥」かスズメ）なら「小鳥」、大きめの鳥が混じれば「鳥」
    -- - 餌台で食べている分と、ひまわりの頭で食べている分は、その場所の一文にする（餌台の種の一文とは重ねない。textHooks.window）。
    --   残りの分は「〜にも」で続ける（同じ種類が別の所にもいる、と分かるように）。
    -- - 場所を書くのは、みんなが同じ所に降りているときだけ（一羽が柵・一羽が芝生、飛んでいる途中、は「来ている」とだけ書く）
    local function windowName(def)
        return def.windowJa or def.ja
    end
    -- whos は { name = 呼び名, n = 数 } の並び。verb は「地面をついばんでいる」、comma は一種類のときに数のあとへ「、」を打つか
    local function birdsSay(whos, verb, comma)
        if #whos == 1 then
            local w = whos[1]
            if w.n <= 3 then return w.name .. "が" .. w.n .. "羽" .. (comma and "、" or "") .. verb end
            if w.n <= 6 then return w.name .. "が何羽か" .. (comma and "、" or "") .. verb end
            return w.name .. (w.n <= 10 and "の小さな群れが" or "の群れが") .. verb
        end
        local total, small = 0, true
        for _, w in ipairs(whos) do
            total = total + w.n
            if w.name ~= "スズメ" and string.sub(w.name, -#"小鳥") ~= "小鳥" then small = false end
        end
        if total <= 3 then
            local items = {}
            for i, w in ipairs(whos) do
                -- 数は名前のあとに置く（「1羽ののどが桃色の小鳥」と「の」が続かないように。Codex 4 巡目）
                items[i] = w.name .. w.n .. "羽"
            end
            local list = #items == 2 and (items[1] .. "と、" .. items[2]) or table.concat(items, "、")
            return list .. "が" .. verb
        end
        local bird = small and "小鳥" or "鳥"
        local whole = total <= 6 and ("何羽かの" .. bird .. "が") or (total <= 10 and (bird .. "の小さな群れが") or (bird .. "の群れが"))
        local names = {}
        for i, w in ipairs(whos) do names[i] = w.name end
        -- 二つの文になる（動いている物の組 1 は、組み立てるときにほかの文とつながないので、間の「。」はこのままでよい）
        return whole .. verb .. "。" .. names[1] .. "や、" .. table.concat(names, "、", 2) .. "が見える"
    end
    snowHooks.birdsSay = birdsSay -- テストの口
    local function kindWindow(list)
        local F = textHooks.fact
        local out = {}
        local first = list[1]
        local def = first.def
        local ja = windowName(def)
        local onTable, onHead, rest = {}, {}, {}
        for _, a in ipairs(list) do
            if a.mode == "table" and not a.path and not a.flight then
                table.insert(onTable, a)
            elseif a.mode == "head" and not a.path and not a.flight then
                table.insert(onHead, a)
            else
                table.insert(rest, a)
            end
        end
        if #onTable > 0 then
            if def.group == "squirrel" then
                table.insert(out, F(1, "feeder", "餌台では", ja .. "がひまわりの種を食べている", nil, "feeder"))
            else
                local who = { name = ja, n = #onTable }
                local f = F(1, "feeder", "餌台では", birdsSay({ who }, "ひまわりの種をついばんでいる", true), nil, "feeder")
                f.who, f.verb, f.comma, f.merge = who, "ひまわりの種をついばんでいる", true, "table"
                table.insert(out, f)
            end
        end
        if #onHead > 0 then
            local who = { name = ja, n = #onHead }
            local f = F(1, "plants", "ひまわりの頭では", birdsSay({ who }, "種をついばんでいる", true), nil, "sunflowerHead")
            f.who, f.verb, f.comma, f.merge = who, "種をついばんでいる", true, "head"
            table.insert(out, f)
        end
        if #rest == 0 then return out end
        local also = #out > 0
        local a1 = rest[1]
        local where = whereOf(a1)
        if def.group == "frog" then
            local topic = a1.mode == "water" and "池の水の中" or (a1.mode == "pad" and "池の睡蓮の葉の上" or "池のふち")
            table.insert(out, F(1, "pond", topic .. (also and "にも" or "には"), ja .. "がいる"))
            return out
        end
        if def.group == "fox" then
            if a1.mode == "ground" then
                table.insert(out, F(1, "lawn", also and "芝生にも" or "芝生には", ja .. "がいる"))
            elseif a1.close and a1.closeAt ~= "field" and not a1.path and not a1.flight then
                table.insert(out, F(1, "field", also and "柵のすぐ外にも" or "柵のすぐ外には", ja .. (def.stands and "が立っている" or "が座っている")))
            else
                table.insert(out, F(1, "field", also and "柵の外の野原にも" or "柵の外の野原には", ja .. "がいる"))
            end
            return out
        end
        if def.group == "squirrel" then
            if where == "木の幹" then
                table.insert(out, F(1, "tree", also and "庭の木の幹にも" or "庭の木の幹には", ja .. "がつかまっている"))
            else
                table.insert(out, F(1, "lawn", where .. (also and "にも" or "には"), ja .. "がいる"))
            end
            return out
        end
        local who = { name = ja, n = #rest }
        -- 「地面をついばんでいる」と書くのは、みんなが芝生に降りて、歩いていなくて、こちらを見ていないときだけ
        -- （見回したときの説明と同じ見方。それ以外は「降りている」とだけ書く。Codex 1 巡目）
        local same, pecking = true, true
        for _, a in ipairs(rest) do
            if a.flight ~= nil or whereOf(a) ~= where then same = false end
            if a.path or a.wary then pecking = false end
        end
        local plain, alsoTopic, tail, merge
        if not same then
            plain, alsoTopic, tail, merge = "庭には", "庭にはほかにも", "来ている", "around"
        elseif where == "柵の上" then
            plain, alsoTopic, tail, merge = "柵の上には", "柵の上にも", "とまっている", "post"
        else
            -- 芝生の鳥は、種類が違っても一つの文にする。「ついばんでいる」か「降りている」かは、まとめたあとに決める（snowHooks.animalWindow）
            plain, alsoTopic, tail, merge = "芝生には", "芝生にも", "降りている", "lawn"
        end
        local f = F(1, "lawn", also and alsoTopic or plain, birdsSay({ who }, tail, false))
        f.who, f.verb, f.comma, f.merge, f.plain, f.also = who, tail, false, merge, plain, also
        if merge == "lawn" then f.pecking = pecking end
        table.insert(out, f)
        return out
    end

    -- 家の窓の文の材料（いなければ空の並び）。種類ごとの材料を、種類のいちばん若い名前の順に並べる。
    -- いつもいるスズメも、ほかの動物と同じに並べる（2026-12-21 カノン: スズメの特別扱いはやめる）
    snowHooks.animalWindow = function()
        local byKind, kinds = {}, {}
        for _, a in pairs(animals) do
            if not a.leaving and a.part.Parent then
                if not byKind[a.kind] then
                    byKind[a.kind] = {}
                    table.insert(kinds, a.kind)
                end
                table.insert(byKind[a.kind], a)
            end
        end
        for _, k in ipairs(kinds) do
            table.sort(byKind[k], function(x, y) return x.part.Name < y.part.Name end)
        end
        table.sort(kinds, function(x, y) return byKind[x][1].part.Name < byKind[y][1].part.Name end)
        -- 同じ所で同じことをしている、種類の違う鳥は一文にする（「芝生ではスズメ3羽と、頭の黒い小鳥2羽が地面をついばんでいる」）。
        -- 一文にした所の文は、その場所の最初の種類の位置に置く
        local out, at = {}, {}
        for _, k in ipairs(kinds) do
            for _, f in ipairs(kindWindow(byKind[k])) do
                local m = f.merge and at[f.merge]
                if m then
                    -- 種類の違う鳥と一つにしたら、場所の言葉は「〜では／〜には」（「〜でも」は、同じ種類がほかの所にもいるときの言い方）
                    table.insert(m.whos, f.who)
                    m.body = birdsSay(m.whos, m.verb, m.comma)
                    if m.plain then m.topic = m.plain end
                    if m.merge == "lawn" then m.pecking = m.pecking and f.pecking end
                else
                    if f.merge then
                        f.whos = { f.who }
                        at[f.merge] = f
                    end
                    table.insert(out, f)
                end
            end
        end
        -- 芝生の鳥: みんなが降りて、歩いていなくて、こちらを見ていないときだけ「地面をついばんでいる」（Codex 2 巡目: 種類をまたいで見る）
        for _, f in ipairs(out) do
            if f.merge == "lawn" then
                local alone = #f.whos == 1 and f.also
                if f.pecking then
                    f.topic, f.body = alone and "芝生でも" or "芝生では", birdsSay(f.whos, "地面をついばんでいる", true)
                else
                    f.topic, f.body = alone and "芝生にも" or "芝生には", birdsSay(f.whos, "降りている", false)
                end
                f.cont = nil
            end
        end
        -- 芝生・木の根もと・池にいる、鳥ではない動物は、同じ場所の文がもう前にあれば「〜もいる」にする
        local placeSaid = {}
        for _, f in ipairs(out) do
            local place = string.match(f.topic, "^(.-)では$") or string.match(f.topic, "^(.-)には$")
                or string.match(f.topic, "^(.-)でも$") or string.match(f.topic, "^(.-)にも$") -- 「芝生でも」の鳥のあとも「〜もいる」（Codex 3 巡目）
            if place and f.whos then placeSaid[place] = true end
            if place and not f.whos and placeSaid[place] and string.sub(f.body, -#"がいる") == "がいる" then
                f.body = string.sub(f.body, 1, -#"がいる" - 1) .. "もいる"
            end
            if place then placeSaid[place] = true end
        end
        return out
    end

    -- 動物を指した「拾う・蹴る・乗る・動かす・上や隣に置く」は、その行動の代わりに動物用の返事を返す（true を返すと入口はそこで終わる）。
    -- 歩いて行く・見る・物を投げる先にするのは、ふつうの行動のまま
    local NO_TOUCH = { Pickup = "name", Kick = "name", Climb = "name", Relocate = "name", Roll = "name", Light = "name", Unmold = "name" }
    snowHooks.animalInput = function(player, inputType, inputData)
        if type(inputData) ~= "table" then return false end
        local key = NO_TOUCH[inputType]
        local name = key and inputData[key]
        if inputType == "Place" then name = inputData.on or inputData.beside end
        if type(name) ~= "string" then return false end
        local part = findWorkspaceChild(name)
        local a = part and animals[part]
        if not a then return false end
        setResult(player, inputType .. "Failed:Animal:" .. a.def.group .. ":" .. name)
        return true
    end
    snowHooks.animalText = function(head, group, name)
        local who = group == "squirrel" and "リス" or (group == "fox" and "キツネ" or (group == "frog" and "カエル" or "小鳥"))
        -- 呼び名は、指された動物の種類から取る（小鳥は、どの種類も「小鳥」）。もう庭にいなければ、型の名前
        local part = type(name) == "string" and findWorkspaceChild(name) or nil
        local a = part and animals[part]
        if a and group ~= "bird" then who = a.def.ja end
        if head == "PickupFailed" then
            if group == "frog" then
                return tostring(name) .. " は" .. who .. "なので、手に持てない作りです。MoveTo でそばへ歩いたり、Look で眺めたりはできます。"
            end
            if a and a.def.stayOut then -- 柵を越えない種類は、柵のすぐ外まで
                return tostring(name) .. " は" .. who .. "なので、手に持てない作りです。ベンチに腰かけて静かに待つと、近くまで寄ってきます。"
            end
            return tostring(name) .. " は" .. who .. "なので、手に持てない作りです。ベンチに腰かけて静かに待つと、そばまで寄ってきます。"
        elseif head == "PlaceFailed" then
            return tostring(name) .. " は" .. who .. "なので、上や隣を指しては置けない作りです。Place の position で場所を指すと、そばに置けます。"
        end
        return tostring(name) .. " は" .. who .. "なので、その行動はできない作りです。MoveTo でそばへ歩いたり、Look で眺めたりはできます。"
    end

    -- DebugAnimal {come = "squirrel", minutes = 10} … その動物を今すぐ呼ぶ／{leave = true} … 帰す／
    -- {stepAt = 時刻（秒）} … 来る時刻の流れを、その時刻だったことにして 1 回まわす／
    -- {familiar = 5} … 会った日の数を決める／{plan = 12} … 今日から 12 日ぶんの訪れを結果に返す（rareOnly = true で、まれな訪れだけ）／
    -- {rare = {kind, chance, months}} … まれに来る種類の行を足す／{come = …, keep = true} … いまいる動物を帰さずに足す
    snowHooks.debugAnimal = function(player, inputData)
        local d = type(inputData) == "table" and inputData or {}
        if d.leave then
            for _, a in pairs(animals) do leave(a, true) end
            setResult(player, "AnimalDebug:leave")
        elseif tonumber(d.familiar) then
            -- kind を渡せば、その種類だけ。渡さなければ、全部の種類
            local n = clampValue(math.floor(tonumber(d.familiar)), 0, FAMILIAR_MAX)
            if type(d.kind) == "string" then
                familiar[d.kind] = n
            else
                for k in pairs(KINDS) do familiar[k] = n end
            end
            setResult(player, "AnimalDebug:familiar:" .. n)
        elseif tonumber(d.stepAt) then
            if not d.keep then -- keep = true なら、いまいる動物も、始めた訪れの覚えも残したまま回す（二度始めないことの確かめ用）
                for _, a in pairs(animals) do remove(a) end
                for seed in pairs(spawned) do spawned[seed] = nil end
            end
            snowHooks.animalStep(tonumber(d.stepAt))
            setResult(player, "AnimalDebug:stepAt:" .. count())
        elseif tonumber(d.plan) then
            local out = {}
            local today = dayIndexOf(os.time())
            for i = 0, math.floor(tonumber(d.plan)) - 1 do
                for _, v in ipairs(planFor(today + i)) do
                    if v.rare or not d.rareOnly then
                        table.insert(out, os.date("!%Y-%m-%d %H:%M", v.t0 + JST_OFFSET) .. "-" .. os.date("!%H:%M", v.t1 + JST_OFFSET)
                            .. " " .. v.kind .. (v.look and " *" or "") .. (v.fed and " +" or "") .. (v.rare and " !" or ""))
                    end
                end
            end
            setResult(player, "AnimalDebug:plan:" .. table.concat(out, " / "))
        elseif type(d.rare) == "table" then
            -- 確かめ用に、まれに来る種類の行を足す（{rare = {kind = "shijukara", chance = 0.01, months = {1, 2}}}）。{rare = {}} で空に戻す
            if type(d.rare.kind) == "string" then
                table.insert(RARE, { kind = d.rare.kind, chance = tonumber(d.rare.chance) or 0, months = d.rare.months })
            else
                for i = #RARE, 1, -1 do table.remove(RARE, i) end
            end
            setResult(player, "AnimalDebug:rare:" .. #RARE)
        elseif type(d.come) == "string" then
            if not d.keep then -- keep = true なら、いま来ている動物を帰さずに足す（重なりの確かめ用）
                for _, a in pairs(animals) do remove(a) end
            end
            local n = come(d.come, os.time() + math.floor((tonumber(d.minutes) or 10) * 60), "debug:" .. tostring(d.seed or os.time()))
            setResult(player, "AnimalDebug:come:" .. d.come .. ":" .. n)
        else
            local names = {}
            for _, a in pairs(animals) do
                table.insert(names, a.part.Name .. "(" .. a.mode .. "/" .. a.pose .. "/" .. string.format("%.1f,%.1f,%.1f", a.x, a.y, a.z) .. ")")
            end
            local fams = {}
            for k, n in pairs(familiar) do table.insert(fams, k .. "=" .. n) end
            table.sort(fams)
            setResult(player, "AnimalDebug:state:fam=" .. table.concat(fams, ",") .. ":" .. table.concat(names, " "))
        end
    end
end

----------------------------------------------------------------------------
-- 家の窓から見える庭（2026-11-13 カノン「もっと庭に行く目的を与えたい」。2026-12-21 一枚の景色の文に作り直した）
----------------------------------------------------------------------------
-- 柚月は家で毎日「外を見る」（programs/life_action の look_outside）を打つ。その空の一行のあとに添える文を、
-- 庭の側で作る。GardenSky の属性 WindowText に載せ、窓の道具が見るだけの口（/spectate/ws）から読む。
-- 窓の役目は、柚月の目の代わり（2026-12-21 カノン）。決まり:
-- - 窓から見える物は、原則すべて書く（数で切らない。2026-12-21 までは 3 つまでだった）。
--   夏の緑の木・冬の葉の無い木も書く（2026-12-22 カノン: 見慣れた景色をどう受け止めるかも柚月に委ねる）。
-- - 並びは、目を引く順（2026-12-21 カノン）: ① 動いている物 → ② 目立って替わったところ → ③ 庭全体の様子 → ④ 静かにある個々の物。
--   「替わったところ」と「その姿が続いている」は分ける（桜なら、咲いたその日と次の日は ②、咲いている間は ④、散っている間は ①）。
--   替わったかどうかは、庭の世界で起きていること（暦・天気の記録・物の様子）だけで決める。柚月が窓を見たかどうかは使わない。
-- - 同じ物のことは、組をまたいでも一つの文にまとめ、その中でいちばん前の組に置く
--   （木の色づき・散る葉・木の下の落ち葉 → 「赤や黄色に色づいた木から葉が散り、木の下には落ち葉が積もっている。」。
--    餌台と、そこで食べている鳥 → 餌台の一文。雪だるまと、まわりの足あと → 雪だるまの一文）。
-- - 同じ組で、同じあたりの物が続くときは、自然につながるものを一文につなぐ（「軒にはつららが下がり、雪の上には小さな足あとが続いている。」）。
--   場所のあとに「、」は打たない（「庭に、」ではなく「庭には」）。
-- - 見えた物を書くだけ。見えない事・景色から推し量れる事情や原因・気持ちの言葉は書かない
--   （餌台に種があることは書いても、鳥が食べに来なかったとは書かない）。誘う文・回数・急がせる語も書かない。
--   足あとの主の名前も書かない（足あとの説明と同じ）。
-- - いまの庭の様子だけから決まる（同じ庭なら同じ文。くじも、柚月が見たかどうかも使わない）。
-- - 長さの限りは窓の道具の側（2000 字。2026-12-22 カノン。超えたら文の切れ目で切る）。
-- - 姿の見える動物は呼び名を書く（スズメは名前・ほかは見た目の呼び名）。鳥の数は数字（「2羽」）。
--
-- 文の材料（fact）: { g = 組 1〜4, area = あたり, topic = 場所の言葉（「軒には」）, body = 文の残り（「つららが下がっている」）,
--   cont = つなぐときの形（「つららが下がり」。無ければつながない）, key = まとめる相手の名前（餌台の鳥なら "feeder"） }
textHooks.fact = function(g, area, topic, body, cont, key)
    -- つなぐ形を書かなければ、「〜ている」で終わる文だけ「〜ていて」でつなげる
    if cont == nil and type(body) == "string" and string.sub(body, -#"ている") == "ている" then
        cont = string.sub(body, 1, -#"いる" - 1) .. "いて"
    end
    return { g = g, area = area, topic = topic or "", body = body, cont = cont, key = key }
end

-- 色づいた木の色の言葉（LeafTone。0 赤・1 だいだい・2 黄・3 赤・4 黄）
textHooks.WINDOW_TONE = { [0] = "赤", [1] = "だいだい色", [2] = "黄色", [3] = "赤", [4] = "黄色" }
textHooks.WINDOW_TONE_ADV = { ["赤"] = "赤く", ["だいだい色"] = "だいだい色に", ["黄色"] = "黄色く" } -- 「赤く色づいている」
textHooks.WINDOW_TONE_ADJ = { ["赤"] = "赤い", ["だいだい色"] = "だいだい色の", ["黄色"] = "黄色い" } -- 「赤い葉が散り」
-- 庭の木の文（柵の中の 2 本と桜。霧氷・木の下の落ち葉・桜の花びらもここにまとめる）。carpet は木の下に落ち葉が積もっているか。
-- - 夏の緑の木も、冬の葉の無い木も書く（2026-12-22 カノン: 季節をつくる大事な景色。見慣れた景色をどう受け止めるかは柚月に委ねる）。
-- - 2 本の段階が違う日（木ごとに数日ずれる）は、木ごとの段階と色のまま書く（Codex 1 巡目: 散っていない木の色を「散る木」に混ぜない）。
--   そのときは「庭では一本の木から赤い葉が散り、もう一本の木は黄色く色づいている。」（2026-12-22 カノン）。
-- - 一つの文につなぐのは二つまで。三つ目からは次の文にする（「木の下には落ち葉が積もっている。」）。
--   同じ動詞が一つの文に二度出ないように、隣どうしの段階では言い方を替える（色づく／葉の色が変わり始める、茂る など）。
-- - 文はみな、その中でいちばん前の組に置き、並べた順のまま続ける（ほかの物の文とはつながない）
textHooks.treeWindow = function(carpet)
    local F = textHooks.fact
    local okState, trees = pcall(fruitHooks.treeState)
    if not okState or type(trees) ~= "table" then trees = {} end
    local new = fruitHooks.WINDOW_NEW_DAYS
    local clauses = {} -- 一つずつの言い分け { g = 組, body = 言い切りの形, cont = つなぐ形（無ければ、その文で切る） }
    local function C(g, body, cont)
        table.insert(clauses, { g = g, body = body, cont = cont })
    end
    -- 桜（Tree_2）。つぼみは小さくて窓からは見えない（つぼみの間は、葉の無い木として下で数える。Codex 1 巡目）
    local sakuraSaid, sakuraLeaves = false, false
    for _, t in ipairs(trees) do
        if t.sakura == 2 then
            sakuraSaid = true
            if t.sakuraAge <= new then
                C(2, "庭の桜が咲いた", "庭の桜が咲き")
            else
                C(4, "庭の桜が咲いている", "庭の桜が咲いていて")
            end
        elseif t.sakura == 3 then
            -- 散っている間は、桜の枝にも若葉が出ている（Leaf = 1）。ほかの木も若葉なら、下の若葉の文で「桜にもほかの木にも」と書く。
            -- ほかの木の様子が違えば、桜の文の中に若葉を書く（Codex 4 巡目: 桜の若葉を書き落とさない）
            sakuraSaid = true
            sakuraLeaves = true
            local otherYoung = false
            for _, o in ipairs(trees) do
                if o ~= t and o.leaf == 1 and not (o.sakura == 2 or o.sakura == 3) then otherYoung = true end
            end
            if otherYoung then
                C(1, "庭の桜から花びらが散っている", "庭の桜から花びらが散っていて")
            else
                C(1, "庭の桜から花びらが散り、枝には若葉が出ている", nil)
            end
        end
    end
    -- 葉（花と散りの間の桜の木は、桜の文が書くので数えない）。段階ごとに木をまとめ、目を引く順に並べる
    -- 6 散り → 5 紅葉 → 4 色づき始め → 1 芽吹き → 2 新緑 → 3 夏の緑 → 0 葉が無い
    local RANK = { [6] = 7, [5] = 6, [4] = 5, [1] = 4, [2] = 3, [3] = 2, [0] = 1 }
    local shown = {}
    for _, t in ipairs(trees) do
        if not (t.sakura == 2 or t.sakura == 3) and RANK[t.leaf] then table.insert(shown, t) end
    end
    table.sort(shown, function(a, b)
        if a.leaf ~= b.leaf then return RANK[a.leaf] > RANK[b.leaf] end
        return tostring(a.name) < tostring(b.name)
    end)
    local groups = {}
    for _, t in ipairs(shown) do
        local last = groups[#groups]
        if last and last.leaf == t.leaf then
            table.insert(last.trees, t)
        else
            table.insert(groups, { leaf = t.leaf, trees = { t } })
        end
    end
    local split = #groups > 1 and not sakuraSaid -- 2 本の段階が違う（文の頭を「庭では」にして、一本の木・もう一本の木と書く）
    -- 木の緑と芝生の緑を一つの文にできるか（「庭の木には緑の葉が茂り、芝生も柵の外の野原も一面の緑に覆われている」。2026-12-22 カノンの例）。
    -- できるのは、木の文が一つの言い分けだけで、芝生がその草の姿（"green" か "young"）のとき
    local greenWith = nil
    local paired = #groups > 1 or sakuraSaid     -- ほかの木のことと並べて書く
    local leafSet = {}
    for _, grp in ipairs(groups) do leafSet[grp.leaf] = true end
    for gi, grp in ipairs(groups) do
        -- その段階の木の色（散り・紅葉の間だけ）と、その段階になって何日目か（いちばん新しい木で見る）
        local tones, seenTone, age, unknown = {}, {}, nil, false
        for _, t in ipairs(grp.trees) do
            local tone = textHooks.WINDOW_TONE[t.tone or -1]
            if not tone then unknown = true end
            if tone and not seenTone[tone] then
                seenTone[tone] = true
                table.insert(tones, tone)
            end
            if not age or (tonumber(t.age) or 0) < age then age = tonumber(t.age) or 0 end
        end
        table.sort(tones) -- 並びを名前で決める（同じ庭なら同じ文）
        -- 色が分からない木がまじっていれば、色は書かない（Codex 1・2 巡目: 赤と決めつけない・分からない木まで赤と読ませない）
        local adv, adj = "", ""
        if not unknown and #tones == 1 then
            adv, adj = textHooks.WINDOW_TONE_ADV[tones[1]] or "", textHooks.WINDOW_TONE_ADJ[tones[1]] or ""
        elseif not unknown and #tones > 1 then
            adv = table.concat(tones, "や") .. "に"
        end
        -- 呼び方: 桜のことを書いたときは「ほかの木」。2 本の段階が違うときは「一本の木」と「もう一本の木」
        local who
        if sakuraSaid then
            who = "ほかの木"
        elseif split then
            who = gi == 1 and "一本の木" or "もう一本の木"
        else
            who = "庭の木"
        end
        local fresh = age <= new
        local leaf = grp.leaf
        -- 呼び方に付ける言葉。「庭では」のすぐあとの一本目は「は／には」を「が／に」にする
        -- （「庭では一本の木は」と、場所を受ける言葉が重ならないように。2 本目は比べる形の「は／には」のまま）
        local function W(p)
            if split and gi == 1 then
                return who .. (({ ["は"] = "が", ["には"] = "に" })[p] or p)
            end
            return who .. p
        end
        if leaf == 6 then
            if paired then
                -- 「一本の木から赤い葉が散り」（ほかの木の「色づいている」と、色づくを重ねない）
                local leaves = (adj ~= "" and adj or "") .. "葉"
                if adj == "" and adv ~= "" then leaves = adv .. "色づいた葉" end
                C(1, W("から") .. leaves .. "が散っている", W("から") .. leaves .. "が散り")
            else
                -- 2 本とも散っていれば「赤や黄色に色づいた木から葉が散っている」
                local from = (adv ~= "" and (adv .. "色づいた木") or who) .. "から"
                C(1, from .. "葉が散っている", from .. "葉が散り")
            end
        elseif leaf == 5 then
            if fresh then
                C(2, W("が") .. adv .. "色づいた", W("が") .. adv .. "色づき")
            else
                C(3, W("は") .. adv .. "色づいている", W("は") .. adv .. "色づき")
            end
        elseif leaf == 4 then
            -- 隣の木が色づいていれば「葉の色が変わり始めている」（色づくを一つの文に二度書かない）
            if leafSet[5] then
                if fresh then
                    C(2, W("の") .. "葉の色が変わり始めた", W("の") .. "葉の色が変わり始め")
                else
                    C(3, W("は") .. "葉の色が変わり始めている", W("は") .. "葉の色が変わり始めていて")
                end
            elseif fresh then
                C(2, W("が") .. "色づき始めた", W("が") .. "色づき始め")
            else
                C(3, W("は") .. "色づき始めている", W("は") .. "色づき始めていて")
            end
        elseif leaf == 1 and sakuraLeaves then
            -- 花びらの散る桜の枝にも、ほかの木にも若葉が出ている
            if fresh then
                C(2, "桜にもほかの木にも若葉が出始めた", "桜にもほかの木にも若葉が出始め")
            else
                C(3, "桜にもほかの木にも若葉が出ている", "桜にもほかの木にも若葉が出ていて")
            end
        elseif leaf == 1 then
            if fresh then
                C(2, W("に") .. "若葉が出始めた", W("に") .. "若葉が出始め")
            else
                C(3, W("には") .. "若葉が出ている", W("には") .. "若葉が出ていて")
            end
        elseif leaf == 2 then
            C(3, W("は") .. "明るい緑の葉に覆われている", W("は") .. "明るい緑の葉に覆われ")
            if not paired then greenWith = "young" end
        elseif leaf == 3 then
            -- 新緑の木と並ぶときは「濃い緑の葉」（「明るい緑の葉」と見分けられるように）
            local green = leafSet[2] and "濃い緑の葉" or "緑の葉"
            C(3, W("には") .. green .. "が茂っている", W("には") .. green .. "が茂り")
            if not paired then greenWith = "green" end
        elseif leaf == 0 then
            if paired then
                C(3, W("は") .. "枝だけになっている", W("は") .. "枝だけになっていて")
            elseif fruitHooks.rimeShown and fruitHooks.rimeShown() then
                -- 霧氷（葉の無い木だけに付く。付いている間は、替わったところ）
                C(2, "庭の木の枝は霧氷で白くなっている", "庭の木の枝は霧氷で白くなり")
            else
                -- 2026-12-22 カノン「庭の木は葉を落とし、枝がむき出しになっている。」（中に「、」があるので、ほかとはつながない）
                C(3, "庭の木は葉を落とし、枝がむき出しになっている", nil)
            end
        end
    end
    -- 木の下（桜の花びら・落ち葉）
    local alone = #clauses == 0
    for _, t in ipairs(trees) do
        if t.sakura == 4 then
            C(4, "桜の木の下には花びらが落ちている", "桜の木の下には花びらが落ち")
        end
    end
    if carpet then
        local where = alone and "庭の木の下には" or "木の下には"
        C(4, where .. "落ち葉が積もっている", where .. "落ち葉が積もり")
    end
    if #clauses == 0 then return {} end
    -- 二つずつ文にする（前の言い分けにつなぐ形があるときだけ）。「庭では」は最初の文の頭に付ける
    local g = 4
    for _, c in ipairs(clauses) do
        if c.g < g then g = c.g end
    end
    local out = {}
    local k = 1
    while k <= #clauses do
        local a, b = clauses[k], clauses[k + 1]
        local body
        if b and a.cont then
            body = a.cont .. "、" .. b.body
            k = k + 2
        else
            body = a.body
            k = k + 1
        end
        local f = F(g, "tree", (#out == 0 and split) and "庭では" or "", body)
        f.cont = nil -- ほかの物の文とはつながない
        table.insert(out, f)
    end
    if #clauses == 1 and greenWith and clauses[1].cont then
        out[1].greenWith, out[1].greenCont = greenWith, clauses[1].cont
    end
    return out
end

-- 積もった雪が替わったところか（天気の記録から。"new" … この 1 日の間に、雪の無い庭が白くなった／
-- "more" … この 1 日の間に 5cm 以上増えた／nil … 替わっていない・分からない）
textHooks.WINDOW_SNOW_HOURS = 24
textHooks.WINDOW_SNOW_MORE = 5
textHooks.snowChange = function()
    local w = lastWeather()
    local depth = tonumber(w and w.snow_depth_cm)
    local items = snowHooks.weatherLog
    if not depth or type(items) ~= "table" then return nil end
    local now = os.time()
    local low = nil
    for _, rec in ipairs(items) do
        local t, d = tonumber(rec.t), tonumber(rec.snow_depth_cm)
        if t and d and t >= now - textHooks.WINDOW_SNOW_HOURS * 3600 and t <= now then
            if not low or d < low then low = d end
        end
    end
    if not low then return nil end
    if low <= 0 and depth > 0 then return "new" end
    if depth - low >= textHooks.WINDOW_SNOW_MORE then return "more" end
    return nil
end

-- 材料を並べて文にする。並びは組の順（同じ組の中は、材料を足した順のまま）。
-- 同じ組・同じあたり・つなぐ形のある物が続けば、二つを一文につなぐ（場所の言葉が同じなら、二つ目では繰り返さない）。
-- どちらかがもう「、」でつないだ文なら、つながない（つなぎが三つ続かないように。2026-12-22 カノン: 連用形のつなぎを続けない）
-- 文の終わりの 5 文字（UTF-8 の文字で数える）
textHooks.tail5 = function(text)
    local chars = {}
    for c in string.gmatch(text, "[^\128-\191][\128-\191]*") do table.insert(chars, c) end
    return table.concat(chars, "", math.max(1, #chars - 4))
end
textHooks.windowCompose = function(facts)
    local list = {}
    for i, f in ipairs(facts) do
        if type(f) == "table" and type(f.body) == "string" and f.body ~= "" then
            table.insert(list, { f = f, i = i })
        end
    end
    table.sort(list, function(a, b)
        if a.f.g ~= b.f.g then return a.f.g < b.f.g end
        return a.i < b.i
    end)
    local text = ""
    local k = 1
    while k <= #list do
        local a = list[k].f
        local b = list[k + 1] and list[k + 1].f
        local plainA = not string.find(a.body, "、", 1, true)
        local plainB = b and not string.find(b.body, "、", 1, true)
        -- 終わりの 5 文字が同じなら、同じ動詞（「咲いている」と「咲いている」）。つなぐと「咲き、…咲いている」と重なるので、つながない
        local sameVerb = b and textHooks.tail5(a.body) == textHooks.tail5(b.body)
        if b and a.g >= 2 and a.g == b.g and a.area == b.area and a.cont and plainA and plainB and not sameVerb then
            text = text .. a.topic .. a.cont .. "、" .. (b.topic == a.topic and "" or b.topic) .. b.body .. "。"
            k = k + 2
        else
            text = text .. a.topic .. a.body .. "。"
            k = k + 1
        end
    end
    return text
end

-- 窓から見える所か（2026-12-22）。柵の中（x ±20・z -24〜10）が "yard"、柵の外で家より手前が "field"（柵の外の野原）。
-- 家の横・裏（z が WINDOW_FAR_Z より奥）は、窓からは見えないので nil
textHooks.WINDOW_FAR_Z = 12
textHooks.placeOf = function(part)
    local p = part.Position
    if math.abs(p.X - 2.35) <= 2.15 * HOUSE.K and p.Z > 8 and p.Z < HOUSE.front then return "yard" end -- 玄関の段と床の上
    if p.Z > textHooks.WINDOW_FAR_Z then return nil end
    if math.abs(p.X) <= 20 and p.Z >= -24 and p.Z <= 10 then return "yard" end
    return "field"
end
-- part が base の上に載っているか（真ん中が base の上の面の内側にあって、base の上の面より上）
textHooks.onTop = function(part, base)
    if not base or not base.Parent then return false end
    local hx, hy, hz = halfExtents(base)
    local p, b = part.Position, base.Position
    return math.abs(p.X - b.X) <= hx + 0.05 and math.abs(p.Z - b.Z) <= hz + 0.05 and p.Y > b.Y + hy - 0.05
end
-- 置いたままの物の呼び名と数え方（誰が置いたかは書かない。2026-12-22 カノン）。数え方の無い物は数を書かない
textHooks.THING_JA = {
    PickupObject = { "積み木", "個" }, Crate = { "木箱", "個" }, Ball = { "赤いボール", "個" }, Ring = { "黄色い輪", "個" },
    Rock = { "灰色の岩", "個" }, Yuzu = { "柚子の実", "個" }, Seeds = { "ひまわりの種" }, AsagaoSeeds = { "朝顔の種" },
    PumpkinSeeds = { "かぼちゃの種" }, Pumpkin = { "かぼちゃ", "個" }, NestBox = { "巣箱", "個" }, Candle = { "ろうそく", "本" },
    IceLantern = { "アイスキャンドル", "個" }, Icicle = { "つらら", "本" }, Snowball = { "雪玉", "個" },
}
textHooks.BLOCK_COLOR_JA = { Pink = "ピンク", Mint = "ミント色", Sky = "水色", Cream = "クリーム色", Slate = "灰色",
    Yellow = "黄色", Gold = "黄色", Sand = "砂色" }
textHooks.SPROUT_WINDOW = { sprout = { "柚子の芽", "出ている" }, seedling = { "柚子の苗", "育っている" }, sapling = { "柚子の若木", "育っている" },
    young = { "柚子の若い木", "育っている" }, tree = { "小さな柚子の木", "育っている" } }
-- 窓から何気なく眺めて分かる数（2026-12-22 カノン: 窓と、庭に出て詳しく見るときとで、分かる細かさを変える）。
-- 3 つまでは数（「2個」）、4〜6 は「いくつか」、7〜10 は「いくつも」、11 からは「たくさん」。中で数えている数は変えず、ゆらぎも足さない。
-- 返すのは言葉と、数をそのまま書いたか
textHooks.APPROX_WORDS = { ["個"] = { "いくつか", "いくつも", "たくさん" }, ["本"] = { "何本か", "何本も", "たくさん" } }
textHooks.approx = function(n, counter)
    if n <= 3 then return n .. counter, true end
    local w = textHooks.APPROX_WORDS[counter] or textHooks.APPROX_WORDS["個"]
    return (n <= 6 and w[1]) or (n <= 10 and w[2]) or w[3], false
end
-- 置いた物の並び（{ name, n, counter }）を、景色の文にする（2026-12-22 カノン: ゲームの持ち物一覧のようにしない）。
-- 4 つからの物（おおよその数）を先に（「色とりどりの積み木がたくさんあり」）、2〜3 の物（数を書く）と一つだけの物（数を書かない）をあとへ
-- （「赤いボールが2個と灰色の岩も見える」）。4 つからの物が無ければ、2〜3 の物を先に（「積み木が3個と木箱が2個あり、灰色の岩も見える」）。
-- verb は言い切り（「ある」）、joint はつなぐ形（「あり」）、also は一つだけの物の結び（「も見える」）
textHooks.thingsScene = function(list, verb, joint, also)
    local rough, exact, ones = {}, {}, {}
    for _, w in ipairs(list) do
        local n = tonumber(w.n) or 0
        if w.counter and n >= 2 then
            local word, isExact = textHooks.approx(n, w.counter)
            table.insert(isExact and exact or rough, w.name .. "が" .. word)
        else
            table.insert(ones, w.name)
        end
    end
    local function andList(items) -- 「Aが2個」「Aが2個とBが3個」「AがN個、BがM個とCがK個」
        if #items == 1 then return items[1] end
        return table.concat(items, "、", 1, #items - 1) .. "と" .. items[#items]
    end
    local function yaList(items) -- 「A」「AやB」「AやB、C」
        if #items == 1 then return items[1] end
        return items[1] .. "や" .. table.concat(items, "、", 2)
    end
    local lead, mid = rough, exact
    if #rough == 0 then lead, mid = exact, {} end
    -- おおよその数の物どうしは「、」で並べる（「積み木がたくさんと」と言わない。Codex 7 巡目）
    local leadText = #rough > 0 and table.concat(rough, "、") or (#exact > 0 and andList(exact) or "") -- 空の並びを andList に渡さない
    if #lead == 0 then return yaList(ones) .. "が" .. verb end
    if #mid == 0 and #ones == 0 then return leadText .. verb end
    local tail
    if #mid == 0 then
        tail = yaList(ones) .. also
    elseif #ones == 0 then
        tail = andList(mid) .. (string.gsub(also, "^も", "")) -- 「赤いボールが2個見える」（「2個も」と読める形にしない）
    else
        tail = table.concat(mid, "、") .. "と" .. yaList(ones) .. also
    end
    return leadText .. joint .. "、" .. tail
end
-- 上の物 upper が、下の物 lower の上に重なっていると言い切れるか（高さと、世界の軸に沿った箱での重なりは、呼ぶ側が見たあと）。
-- 2026-12-22 カノン: 斜めに置いた物は、世界の軸に沿った箱だと実際より広く見えて、触れていない隣の物まで重なっていると取り違える。
-- 確証の無い物は、位置関係の文だけを書かない（物があることは、置いた物の文が書く）。書き落としは許し、取り違えは許さない（Codex 9 巡目）:
-- - 上の物も下の物も箱の形（積み木と木箱だけ。ボール・輪・雪玉・実・岩・ろうそく、屋根のある巣箱、山の形の種は、箱として見ると実際と違う。Codex 10 巡目）
-- - 上の物も下の物も、ほぼ傾いていない（傾いた物は、いちばん低い所が下の物の外に出ることがある）
-- - 上の物の真ん中が、下の物の上の面（下の物の向きで見る）の内側にある
textHooks.BOX_ROLES = { PickupObject = true, Crate = true }
textHooks.surelyOn = function(upper, lower)
    local function boxUpright(part)
        return textHooks.BOX_ROLES[tostring(part:GetAttribute("RenderRole"))] == true and part.CFrame.UpVector.Y > 0.9999
    end
    if not (boxUpright(upper) and boxUpright(lower)) then return false end
    local cf = lower.CFrame
    local r, l = cf.RightVector, cf.LookVector
    local d = upper.Position - lower.Position
    local x = r.X * d.X + r.Y * d.Y + r.Z * d.Z
    local z = l.X * d.X + l.Y * d.Y + l.Z * d.Z
    return math.abs(x) <= lower.Size.X / 2 and math.abs(z) <= lower.Size.Z / 2
end
-- 柚子の実の色（見回したときの説明と同じ区切り）
textHooks.yuzuColor = function(part)
    local r = tonumber(part:GetAttribute("Ripeness")) or 1
    if r < 0.34 then return 1, "青い" end
    if r < 0.85 then return 2, "色づきかけの" end
    return 3, "黄色い"
end

-- 庭に置いたままの物・餌台・バケツ・巣箱・柚子の木・池・花壇・雪や霜をかぶった物の文（2026-12-22 カノン:
-- 「柚月が窓から視認できる世界を、可能な限り忠実に伝える」。空の状態も、見えている姿として書く。無くなった理由は書かない）。
-- 昼だけ（夜は暗くて見分けられない）。feederTaken … 餌台で動物が食べている文がもうあるか
textHooks.thingsWindow = function(sky, feederTaken, facts)
    local F = textHooks.fact
    local out = {}
    local placeOf, onTop = textHooks.placeOf, textHooks.onTop
    local feeder = snowHooks.feeder and snowHooks.feeder.table and snowHooks.feeder.table() or nil
    local bench = findWorkspaceChild("Bench_1")
    local fieldPart = findWorkspaceChild("Field")
    local function visible(part)
        return part.Parent ~= nil and part:GetAttribute("AtHome") ~= true and not isHeld(part) and placeOf(part) ~= nil
    end
    -- 物を、置き場所ごとに数える
    local at = { yard = {}, field = {}, bench = {}, feeder = {} } -- 場所 -> 呼び名 -> { name, n, counter, order }
    local stacked = {} -- 上の物の呼び名 -> 下の物の呼び名 -> 数（ほかの物の上に重なっている物）
    local inPile = {} -- 呼び名 -> 物 -> true（同じ呼び名どうしで積み重なっている物。上の物も下の物も。「どれも」か「一部」かを決める）
    local nameOf = {} -- 物 -> 数えたときの呼び名（下の物の呼び名に使う）
    local order = 0
    local blockColors = {} -- 置き場所 -> 色の名前 -> true
    local yardParts = {} -- 柵の中の物（重なっているかを、あとで見る）
    local cands = {} -- 下に来ているかを見る相手（置いたままの物）
    local sprouts = {}
    local hung = 0
    -- 餌台が「上にある」と数えている種は、盆の縁から少しはみ出ていても餌台の物（Codex 5 巡目）
    local tableSeeds = {}
    if snowHooks.feeder and snowHooks.feeder.seeds then
        local okSeeds, list = pcall(snowHooks.feeder.seeds)
        if okSeeds and type(list) == "table" then
            for _, sd in ipairs(list) do tableSeeds[sd] = true end
        end
    end
    local function count(where, name, counter)
        local list = at[where]
        if not list[name] then
            order = order + 1
            list[name] = { name = name, n = 0, counter = counter, order = order }
        end
        list[name].n = list[name].n + 1
    end
    local yuzuTrees = { Tree_3 = { n = 0 }, Tree_4 = { n = 0 } }
    local yuzuColors = {}
    for _, part in ipairs(Workspace:GetChildren()) do
        local role = part:IsA("Part") and part:GetAttribute("RenderRole") or nil
        if role == "Yuzu" and part:GetAttribute("OnTree") == true then
            local t = yuzuTrees[tostring(part:GetAttribute("FromTree"))]
            if t and part.Parent then
                t.n = t.n + 1
                local k, ja = textHooks.yuzuColor(part)
                yuzuColors[k] = ja
            end
        elseif role == "YuzuSprout" then
            if visible(part) and part:GetAttribute("Absent") ~= true then
                local sp = textHooks.SPROUT_WINDOW[tostring(part:GetAttribute("SproutStage"))]
                if sp then
                    local where = placeOf(part)
                    local key = where .. ":" .. sp[1]
                    sprouts[key] = sprouts[key] or { name = sp[1], verb = sp[2], n = 0, where = where }
                    sprouts[key].n = sprouts[key].n + 1
                end
            end
        elseif role == "NestBox" and part:GetAttribute("HungOn") ~= nil then
            if visible(part) then hung = hung + 1 end
        elseif role == "Snowball" and part:GetAttribute("SnowmanId") ~= nil then
            -- 雪だるまの一部は、雪だるまの文
        elseif role and textHooks.THING_JA[role] and visible(part) then
            local ja = textHooks.THING_JA[role]
            local name, counter = ja[1], ja[2]
            if role == "Snowball" and part.Size.X > 1.2 then name = "大きな雪玉" end
            if role == "IceLantern" and part:GetAttribute("HasCandle") ~= true then name = "バケツの形をした氷" end
            if role == "Yuzu" then
                local _, cja = textHooks.yuzuColor(part)
                name = cja .. "柚子の実"
            end
            if feeder and (tableSeeds[part] or onTop(part, feeder)) then
                count("feeder", name, counter)
            elseif fieldPart and (role == "Seeds" or role == "AsagaoSeeds" or role == "PumpkinSeeds" or role == "Pumpkin")
                and math.abs(part.Position.X - fieldPart.Position.X) <= fieldPart.Size.X / 2 + 0.3
                and math.abs(part.Position.Z - fieldPart.Position.Z) <= fieldPart.Size.Z / 2 + 0.3 then
                -- 畑の上の種・かぼちゃは、畑の文
            elseif bench and onTop(part, bench) then
                count("bench", name, counter)
            else
                local where = placeOf(part)
                count(where, name, counter)
                if where == "yard" then table.insert(yardParts, { part = part, name = name }) end
            end
            -- 積み木の色は、置き場所ごとに（Codex 5 巡目）
            if role == "PickupObject" then
                local where = (feeder and (tableSeeds[part] or onTop(part, feeder)) and "feeder") or (bench and onTop(part, bench) and "bench") or placeOf(part)
                blockColors[where] = blockColors[where] or {}
                blockColors[where][tostring(part:GetAttribute("ItemColorName"))] = true
            end
            table.insert(cands, part)
            nameOf[part] = name
        end
    end
    -- 積み木の呼び名（その場所の色がいくつかあれば「色とりどりの」）
    local function blockNameAt(where)
        local colorList = {}
        for c in pairs(blockColors[where] or {}) do table.insert(colorList, c) end
        if #colorList >= 2 then return "色とりどりの積み木" end
        if #colorList == 1 and textHooks.BLOCK_COLOR_JA[colorList[1]] then
            return textHooks.BLOCK_COLOR_JA[colorList[1]] .. "の積み木"
        end
        return "積み木"
    end
    -- 並べるときの形（積み木は色を付けた呼び名。key は数えたときの呼び名）
    local function listOf(where)
        local list = {}
        for key, w in pairs(at[where]) do
            table.insert(list, { key = key, name = key == "積み木" and blockNameAt(where) or w.name, n = w.n, counter = w.counter, order = w.order })
        end
        table.sort(list, function(x, y) return x.order < y.order end)
        return list
    end
    -- 柵の中で、ほかの物の上に重なっている物: 下の面が、ほかの物の上の面に接していて、上から見た広がりが重なっている
    -- （Codex 5 巡目: 高さだけで見ると、薄い種の上の積み木を書き落とし、飛んでいる途中の物を重なっていると書く。
    --   二つの積み木の間にまたがって載っている積み木もあるので、真ん中ではなく広がりで見る）
    -- 地面に接している物は数えない。接しているかの許しは、積んだ物で実際に出る差（0 に近い）に合わせて小さく（Codex 6 巡目）
    local isYard = {} -- 柵の中に数えた物（「どれも」を決めるときは、庭に数えた物だけを見る。Codex 8 巡目）
    for _, y in ipairs(yardParts) do isYard[y.part] = true end
    for _, y in ipairs(yardParts) do
        local seenLower = {}
        local yx, hy, yz = halfExtents(y.part)
        local bottom = y.part.Position.Y - hy
        for _, o in ipairs(cands) do
            if bottom > 0.08 and o ~= y.part and o.Parent then
                local ox, oy, oz = halfExtents(o)
                if math.abs((o.Position.Y + oy) - bottom) <= 0.06 and math.abs(y.part.Position.X - o.Position.X) < ox + yx - 0.05
                    and math.abs(y.part.Position.Z - o.Position.Z) < oz + yz - 0.05 and o.Position.Y < y.part.Position.Y
                    and textHooks.surelyOn(y.part, o) then
                    -- 二つの物にまたがっていれば、どちらの上にものっている（同じ呼び名の土台二つなら一度だけ数える。Codex 7 巡目）
                    local lower = nameOf[o] or "ほかの物"
                    if not seenLower[lower] then
                        seenLower[lower] = true
                        stacked[y.name] = stacked[y.name] or {}
                        stacked[y.name][lower] = (stacked[y.name][lower] or 0) + 1
                    end
                    if lower == y.name then
                        inPile[y.name] = inPile[y.name] or {}
                        inPile[y.name][y.part] = true
                        if isYard[o] then inPile[y.name][o] = true end
                    end
                end
            end
        end
    end

    -- 餌台（動物が食べている文があれば、そこに無い物だけ「ほかに」。種も殻も物も無ければ「何ものっていない」）
    if feeder and placeOf(feeder) then
        local list = listOf("feeder")
        -- 食べたあとの殻は、ほかの物と一緒でも書く（Codex 5 巡目）
        if snowHooks.feeder.husks and snowHooks.feeder.husks() then
            table.insert(list, { key = "ひまわりの種の殻", name = "ひまわりの種の殻" })
        end
        if feederTaken then
            local rest = {}
            for _, w in ipairs(list) do
                if w.name ~= "ひまわりの種" and w.name ~= "ひまわりの種の殻" then table.insert(rest, w) end
            end
            -- 種と殻は、食べている動物の文が書いている
            if #rest > 0 then table.insert(out, F(4, "feeder", "餌台には", "ほかに" .. textHooks.thingsScene(rest, "のっている", "のっていて", "ものっている"), nil)) end
        elseif #list > 0 then
            table.insert(out, F(4, "feeder", "餌台には", textHooks.thingsScene(list, "のっている", "のっていて", "ものっている"), nil))
        else
            table.insert(out, F(4, "feeder", "餌台には", "何ものっていない"))
        end
    end

    -- 外に置いたバケツ（凍ったところは替わったところ。水・空は、静かにある物。底に少しの雨水は窓からは見えないので、空と同じ）
    local bk = { shell = 0, thin = 0, water = 0, empty = 0 }
    local total = 0
    for part, kind in pairs(iceObjects) do
        if kind == "Bucket" and visible(part) then
            local st = bucketStage(part)
            local key = (st == "shell" and "shell") or (st == "thin" and "thin") or ((st == "water" or st == "half") and "water") or "empty"
            bk[key] = bk[key] + 1
            total = total + 1
        end
    end
    if total > 0 then
        -- 状態ごとの言い方: { 組, 「は」で受ける形, 言い分け }
        local SAY = {
            { "shell", 2, "は", "白く凍っている" },
            { "thin", 2, "は", "水に薄い氷が張っている" },
            { "water", 4, "には", "水が入っている" },
            { "empty", 4, "の中は", "空に見える" }, -- 底に少しの雨水があっても窓からは見えない（Codex 5 巡目: 空と断言しない）
        }
        local kinds = 0
        for _, sy in ipairs(SAY) do if bk[sy[1]] > 0 then kinds = kinds + 1 end end
        local said = 0
        for _, sy in ipairs(SAY) do
            local n = bk[sy[1]]
            if n > 0 then
                local topic
                if kinds == 1 then
                    topic = "外に置いたバケツ" .. sy[3] .. (n > 3 and "どれも" or (n > 1 and (n .. "個とも") or ""))
                elseif total == 2 then
                    -- 二つで様子が違えば「一つ」「もう一つ」（数をわざわざ書かない。2026-12-22 カノン）
                    topic = (said == 0 and "外に置いたバケツの一つ" or "もう一つ") .. sy[3]
                elseif said == 0 then
                    topic = "外に置いたバケツのうち" .. (textHooks.approx(n, "個")) .. sy[3]
                else
                    topic = (said == kinds - 1 and kinds > 2 and "残りの" or "ほかの") .. (textHooks.approx(n, "個")) .. sy[3]
                end
                said = said + 1
                table.insert(out, F(sy[2], "yard", topic, sy[4], nil))
            end
        end
    end

    -- 置いたままの物（庭・柵の外の野原・ベンチの上）。誰が置いたかは書かない
    local yard = listOf("yard")
    if #yard > 0 then table.insert(out, F(4, "yard", "庭には", textHooks.thingsScene(yard, "ある", "あり", "も見える"), nil)) end
    -- 重なっている物は、何の上に重なっているかを書く（実際に接している物だけ。分からない位置関係は補わない）
    for _, w in ipairs(yard) do
        local rel = stacked[w.key]
        if rel then
            local lowers = {}
            for lower in pairs(rel) do table.insert(lowers, lower) end
            table.sort(lowers)
            for _, lower in ipairs(lowers) do
                local n, total = rel[lower], w.n or 1
                local c = w.counter or ""
                local body
                if total > 1 and (total > 3 or c == "") then
                    -- 数をおおよそで書いた物（と、数え方の無い物）は、重なっている数も書かない（2026-12-22 カノン「積み木の一部は積み重なっている」）
                    if lower == w.key then
                        local piled = 0
                        for _ in pairs(inPile[w.key] or {}) do piled = piled + 1 end
                        -- 塔が二つでも、全部がどこかで重なっていれば「どれも」（上にのっている数だけでは分からない。Codex 7 巡目）
                        body = w.key .. (piled >= total and "はどれも積み重なっている" or "の一部は積み重なっている")
                    elseif n == total then
                        body = w.key .. "はどれも" .. lower .. "の上にのっている"
                    else
                        body = w.key .. "の一部は" .. lower .. "の上にのっている"
                    end
                elseif lower == w.key then
                    if total == 1 then
                        -- 柵の中には一つだけで、下の同じ物はベンチなど別の所に数えた物（数を書かない。Codex 8 巡目）
                        body = w.key .. "はほかの" .. w.key .. "の上にのっている"
                    elseif total == 2 and n == 1 then
                        body = w.key .. "は2" .. c .. "積み重なっている"
                    else
                        body = w.key .. "のうち" .. n .. c .. "は、ほかの" .. w.key .. "の上に重なっている"
                    end
                elseif total == 1 then
                    body = w.key .. "は" .. lower .. "の上にのっている"
                elseif n == total then
                    body = w.key .. "は" .. total .. c .. "とも" .. lower .. "の上にのっている"
                else
                    body = w.key .. "のうち" .. n .. c .. "は" .. lower .. "の上にのっている"
                end
                table.insert(out, F(4, "yard", "", body, false))
            end
        end
    end
    local benchList = listOf("bench")
    if #benchList > 0 then table.insert(out, F(4, "yard", "ベンチの上には", textHooks.thingsScene(benchList, "ある", "あり", "も見える"), nil)) end
    local fieldList = listOf("field")
    if #fieldList > 0 then table.insert(out, F(4, "field", "柵の外の野原には", textHooks.thingsScene(fieldList, "ある", "あり", "も見える"), nil)) end
    -- 柚子の芽・苗（「出ている」「育っている」）
    local spList = {}
    for _, sp in pairs(sprouts) do table.insert(spList, sp) end
    table.sort(spList, function(x, y) return x.where .. x.name > y.where .. y.name end) -- 庭（yard）が先
    for _, sp in ipairs(spList) do
        table.insert(out, F(4, "plants", sp.where == "field" and "柵の外の野原には" or "庭には", sp.name .. "が" .. (sp.n >= 2 and (textHooks.approx(sp.n, "本")) or "") .. sp.verb, nil))
    end

    -- 木に掛けた巣箱（小鳥が使っている間は、巣箱の節の文がある。使っていない間も、掛かっている姿を書く）
    if hung > 0 then
        local inUse = false
        for _, f in ipairs(facts) do
            if type(f.topic) == "string" and string.find(f.topic, "巣箱", 1, true) then inUse = true end
        end
        if not inUse then
            table.insert(out, F(4, "tree", "庭の木には", "巣箱が" .. (hung >= 2 and (textHooks.approx(hung, "個")) or "") .. "掛かっている", nil))
        end
    end

    -- 柚子の木（柵の中の 2 本）: 実の色と数・花・つぼみ。あたりは "yuzu"（花壇など、ほかの物の文とはつながない）。実の無い季節は、実が無いことも書く
    local treesSeen, withFruit, fruitTotal = 0, 0, 0
    local blossom = 0
    for name, t in pairs(yuzuTrees) do
        local tree = findWorkspaceChild(name)
        if tree and placeOf(tree) then
            treesSeen = treesSeen + 1
            fruitTotal = fruitTotal + t.n
            if t.n > 0 then withFruit = withFruit + 1 end
            local b = tonumber(tree:GetAttribute("Blossom")) or 0
            if b > blossom then blossom = b end
        end
    end
    if treesSeen > 0 then
        local colors = {}
        for k = 1, 3 do if yuzuColors[k] then table.insert(colors, yuzuColors[k] .. "実") end end
        local many = fruitTotal >= 2 and (textHooks.approx(fruitTotal, "個")) or "" -- 一つなら数を書かない
        if blossom == 2 then
            table.insert(out, F(4, "yuzu", "柚子の木には", "白い花が咲いている", "白い花が咲き"))
        elseif blossom == 1 then
            table.insert(out, F(4, "yuzu", "柚子の木には", "白いつぼみが付いている", "白いつぼみが付き"))
        elseif fruitTotal == 0 then
            table.insert(out, F(4, "yuzu", "柚子の木は", "緑の葉が茂り、実はついていない", nil))
        elseif treesSeen > 1 and withFruit < treesSeen then
            table.insert(out, F(4, "yuzu", "柚子の木の一本には", table.concat(colors, "と") .. "が" .. many .. "ついていて、もう一本には実がついていない", nil))
        else
            table.insert(out, F(4, "yuzu", "柚子の木には", table.concat(colors, "と") .. "が" .. many .. "ついている"))
        end
    end

    -- 池（睡蓮の葉は一年中。青いイトトンボが来ていれば、その文にまとめる。カエルが葉の上にいれば、その文がある）
    local pond = findWorkspaceChild("Pond")
    if pond and placeOf(pond) then
        local frogSaid = false
        for _, f in ipairs(facts) do
            if type(f.topic) == "string" and string.find(f.topic, "睡蓮", 1, true) then frogSaid = true end
        end
        if pond:GetAttribute("Dragonfly") == "blue" then
            table.insert(out, F(1, "pond", "池には", "睡蓮の葉が浮かび、その上を青いイトトンボが飛んでいる", nil))
        elseif sky.SnowPlay == true then
            table.insert(out, F(4, "pond", "池の睡蓮の葉には", "雪が積もっている"))
        elseif not frogSaid then
            table.insert(out, F(4, "pond", "池には", "睡蓮の葉が浮かんでいる"))
        end
    end

    -- 花壇（咲いている間の文と蝶は textHooks.window の花の節。芽・つぼみ・土と枯れた茎の姿をここで書く。雪の間は、雪をかぶった物の文）
    if sky.FlowersHidden ~= true and sky.FlowerStage ~= 3 and #partsWithRole("FlowerBed", function(b) return b:GetAttribute("AtHome") ~= true end) > 0 then
        if sky.FlowerStage == 2 then
            table.insert(out, F(4, "plants", "花壇には", "つぼみが付いている", "つぼみが付き"))
        elseif sky.FlowerStage == 1 then
            table.insert(out, F(4, "plants", "花壇には", "小さな芽が出ている", "小さな芽が出ていて"))
        else
            table.insert(out, F(4, "plants", "花壇には", "土と枯れた茎だけが見える", nil))
        end
    end

    -- 雪をかぶった物（積もっている間は、上を向いた面が白い。飛び石は一面の雪なら埋もれる）。
    -- 霜の間は、屋根やベンチの上も白っぽい（「空と地面に起きること」の節。絵も同じ）
    if sky.SnowPlay == true then
        local list = {}
        if bench then table.insert(list, "ベンチ") end
        table.insert(list, "柵")
        if findWorkspaceChild("Shed") then table.insert(list, "物置の屋根") end
        if #partsWithRole("FlowerBed", function(b) return b:GetAttribute("AtHome") ~= true end) > 0 then table.insert(list, "花壇") end
        if treesSeen > 0 then table.insert(list, "柚子の木の葉") end
        local open = false -- 玄関の屋根の下の物には、雪が積もらない（絵も同じ）
        for _, y in ipairs(yardParts) do
            if not HOUSE.onPorch(y.part.Position.X, y.part.Position.Z) then open = true end
        end
        if open then table.insert(list, "置いてある物の上") end
        local buried = (tonumber(sky.SnowCover) or 0) >= 0.9
        if not buried then table.insert(list, "飛び石") end
        local what = list[1]
        if #list == 2 then
            what = list[1] .. "や" .. list[2]
        elseif #list > 2 then
            what = list[1] .. "や" .. list[2] .. "、" .. table.concat(list, "、", 3)
        end
        if buried then
            table.insert(out, F(3, "yard", "飛び石は", "雪に埋もれていて、" .. what .. "にも雪が積もっている", nil))
        else
            table.insert(out, F(3, "yard", "", what .. "にも雪が積もっている", nil))
        end
    elseif sky.GroundFrost == true then
        table.insert(out, F(2, "yard", "", "ベンチや柵、物置の屋根も霜で白っぽくなっている", nil))
    end
    return out
end

-- 柵の外の木（柚子ではない Tree_Out_1〜5。窓から見える所にある物だけ）の文（2026-12-22 カノン: 窓から見える位置なら書く）。
-- 庭の木と同じ暦・木ごとのずれ（木の属性 Leaf・LeafTone・Rime）。段階が違う木があれば、本数ごとに書く。
-- 返すのは、文の材料と、全部が同じ段階ならその段階（遠くの林と同じ姿なら一つの文にまとめるため）
textHooks.OUTSIDE_TREE_PHRASE = {
    [0] = "葉を落としている", [1] = "若葉が出始めている", [2] = "明るい緑の葉に覆われている", [3] = "緑の葉が茂っている",
    [4] = "色づき始めている", [6] = "葉が散りかけている",
}
textHooks.outsideTreesWindow = function()
    local F = textHooks.fact
    local groups, byLeaf, total, rime = {}, {}, 0, true
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("BasePart") and part:GetAttribute("RenderRole") == "Tree" and part:GetAttribute("Fruit") ~= "yuzu"
            and string.match(part.Name, "^Tree_Out_") and textHooks.placeOf(part) == "field" then
            local leaf = tonumber(part:GetAttribute("Leaf"))
            if leaf then
                total = total + 1
                if part:GetAttribute("Rime") ~= true then rime = false end
                if not byLeaf[leaf] then
                    byLeaf[leaf] = { leaf = leaf, n = 0, tones = {} }
                    table.insert(groups, byLeaf[leaf])
                end
                byLeaf[leaf].n = byLeaf[leaf].n + 1
                local tone = textHooks.WINDOW_TONE[tonumber(part:GetAttribute("LeafTone")) or -1]
                if tone then byLeaf[leaf].tones[tone] = true end
            end
        end
    end
    if total == 0 then return nil, nil end
    -- 目を引く順（庭の木の文と同じ）
    local RANK = { [6] = 7, [5] = 6, [4] = 5, [1] = 4, [2] = 3, [3] = 2, [0] = 1 }
    table.sort(groups, function(a, b) return (RANK[a.leaf] or 0) > (RANK[b.leaf] or 0) end)
    local function phrase(grp)
        if grp.leaf == 5 then
            local tones = {}
            for t in pairs(grp.tones) do table.insert(tones, t) end
            table.sort(tones)
            local adv = #tones == 1 and (textHooks.WINDOW_TONE_ADV[tones[1]] or "") or (#tones > 1 and (table.concat(tones, "や") .. "に") or "")
            return adv .. "色づいている"
        end
        -- 色づいた木と並ぶときは「葉の色が変わり始めている」（色づくを一つの文に二度書かない）
        if grp.leaf == 4 and byLeaf[5] then return "葉の色が変わり始めている" end
        return textHooks.OUTSIDE_TREE_PHRASE[grp.leaf] or ""
    end
    if #groups == 1 then
        if groups[1].leaf == 0 and rime then
            return F(2, "near", "柵の外の木は", "枝に霧氷が付いて白くなっている"), "rime"
        end
        return F(3, "near", "柵の外の木は", phrase(groups[1])), groups[1].leaf
    end
    -- 段階の違う木があれば、姿ごとの木の数と、残りの木の姿（2026-12-22 カノン: 「1本は葉が散りかけていて」のような助詞の重なりを
    -- 避けて「柵の外では葉が散りかけた木が1本あり、ほかの木はだいだい色や赤や黄色に色づいている」）。
    -- 場所のあとに「、」は打たない（窓の文の決まり）。言い方は「〜ている」なので、木に掛ける形は「〜た」
    local function adnominal(ph)
        if string.sub(ph, -#"ている") == "ている" then return string.sub(ph, 1, -#"ている" - 1) .. "た" end
        if string.sub(ph, -#"でいる") == "でいる" then return string.sub(ph, 1, -#"でいる" - 1) .. "だ" end
        return ph
    end
    local parts = {}
    for i, grp in ipairs(groups) do
        if i < #groups then
            table.insert(parts, adnominal(phrase(grp)) .. "木が" .. (textHooks.approx(grp.n, "本")))
        end
    end
    local body = table.concat(parts, "、") .. "あり、ほかの木は" .. phrase(groups[#groups])
    return F(3, "near", "柵の外では", body, false), nil
end

-- 庭園灯の明かりの中にある物の呼び名
textHooks.LAMP_NEAR = { Bench = "ベンチ", Pond = "池", FeedTable = "餌台", FlowerBed = "花壇", Shed = "物置", Sign = "看板", Field = "畑" }
textHooks.window = function(sky)
    local function outside(part)
        return part.Parent ~= nil and part:GetAttribute("AtHome") ~= true and not isHeld(part)
    end
    local F = textHooks.fact
    local facts = {}
    local function add(f)
        if type(f) == "table" and f.body then table.insert(facts, f) end
    end
    local function addAll(list)
        if type(list) == "table" then
            for _, f in ipairs(list) do add(f) end
        end
    end
    local seen = sky and sky.DayPhase ~= nil and sky.DayPhase ~= "night" -- 明るくて、庭が見えるか（昼か夜か分からないときも書かない）

    -- 庭に来ている動物（「庭に来る動物」の節。いつもいるスズメも同じ並び）。夜は暗くて見えない（Codex 1 巡目）
    local animalFacts = seen and snowHooks.animalWindow and snowHooks.animalWindow() or {}
    addAll(animalFacts)
    local feederTaken = false
    for _, f in ipairs(animalFacts) do
        if f.key == "feeder" then feederTaken = true end
    end

    -- 虫と渡り鳥（渡り鳥の群れ・蛍・とんぼ。蝶は下の花壇の一文に入る）
    local butterfly = nil
    if sky and sky.DayPhase ~= nil and fruitHooks.passersWindow then
        local passers
        passers, butterfly = fruitHooks.passersWindow(sky)
        addAll(passers)
    end

    -- 空と地面に起きること（ダイヤモンドダスト・虹・朝もや・霜・水たまり。夜は暗くて見えない）
    if seen and fruitHooks.groundWindow then
        addAll(fruitHooks.groundWindow(sky))
    end

    -- 巣箱（小鳥が使っている間だけ。夜は暗くて見えない）
    if seen and snowHooks.nest then
        add(snowHooks.nest.window())
    end

    -- 火（暗い間だけ。昼は窓からは見えない）
    if sky and sky.DayPhase ~= "day" then
        local lantern, candle = false, false
        for part, kind in pairs(iceObjects) do
            if isLit(part) and outside(part) then
                if kind == "IceLantern" then lantern = true elseif kind == "Candle" then candle = true end
            end
        end
        if lantern and candle then
            add(F(1, "yard", "庭では", "アイスキャンドルとろうそくの火が灯っている"))
        elseif lantern then
            add(F(1, "yard", "庭では", "アイスキャンドルの火が灯っている"))
        elseif candle then
            add(F(1, "yard", "庭では", "ろうそくの火が灯っている"))
        end
    end

    -- 庭園灯（灯っている間だけ。毎晩のことなので ④。明かりの中にある、いちばん近い物のあたりを書く）
    if snowHooks.lampLit and snowHooks.lampLit(sky) then
        for _, part in ipairs(Workspace:GetChildren()) do
            local where = part:IsA("BasePart") and part:GetAttribute("RenderRole") == "GardenLamp" and part:GetAttribute("Absent") ~= true and textHooks.placeOf(part) or nil
            if where then
                local near, best = nil, 7
                for _, o in ipairs(Workspace:GetChildren()) do
                    local word = o:IsA("BasePart") and textHooks.LAMP_NEAR[o:GetAttribute("RenderRole") or ""] or nil
                    if word and o:GetAttribute("AtHome") ~= true and o:GetAttribute("Absent") ~= true and textHooks.placeOf(o) == where then -- 窓から見える、同じ側の物だけ
                        local d = math.sqrt((o.Position.X - part.Position.X) ^ 2 + (o.Position.Z - part.Position.Z) ^ 2)
                        if d < best then near, best = word, d end
                    end
                end
                add(F(4, where, where == "field" and "柵の外では" or "",
                    near and ("庭園灯が灯り、" .. near .. "のあたりを照らしている") or "庭園灯が灯っている", nil))
            end
        end
    end

    -- 雪（積もったところは替わったところ。積もっている間は、庭全体の様子）
    if sky and sky.SnowPlay == true then
        local okChange, change = pcall(textHooks.snowChange)
        change = okChange and change or nil
        if change == "new" then
            add(F(2, "yard", "庭は", "雪で白くなった", "雪で白くなり"))
        elseif change == "more" then
            add(F(2, "yard", "庭には", "新しい雪が積もっている", "新しい雪が積もり"))
        elseif (tonumber(sky.SnowCover) or 0) >= 0.9 then
            add(F(3, "yard", "庭は", "一面の雪に覆われている", "一面の雪に覆われ"))
        else
            add(F(3, "yard", "庭は", "雪で白くなっている", "雪で白くなり"))
        end
    end

    -- 庭の木（桜・葉・霧氷・木の下の落ち葉）と落ち葉の山、芝生と野原の草の色、野原の向こうの林・遠くの丘の畑・山並み。夜は暗くて見えない。
    -- 同じ組の中では、積もった雪（庭全体）のあと（2026-12-22: 雪に覆われた庭が先に目に入る）
    if seen then
        -- 芝生と野原の草の色（雪に隠れている間は書かない）。霜があれば、霜の文（組 ②）に芝生の様子を入れた一文にする
        local grass = fruitHooks.grassWindow and fruitHooks.grassWindow() or nil
        local frost = nil
        for _, f in ipairs(facts) do
            if f.key == "frost" then frost = f end
        end
        if grass and frost and grass.frost then
            frost.topic, frost.body, frost.cont = "", grass.frost, nil
            grass = nil
        end
        local pileFacts, carpet = nil, false
        if fruitHooks.leavesWindow then
            pileFacts, carpet = fruitHooks.leavesWindow()
        end
        local treeFacts = textHooks.treeWindow(carpet)
        -- 木の緑と芝生の緑は一つの文にする（「庭の木には緑の葉が茂り、芝生も柵の外の野原も一面の緑に覆われている」。2026-12-22 カノンの例）
        local t1 = treeFacts[1]
        if #treeFacts == 1 and t1.greenCont and grass and (grass.look == "green" or grass.look == "young") and grass.g == t1.g then
            t1.body = t1.greenCont .. "、" .. grass.topic .. grass.body
            grass = nil
        end
        addAll(treeFacts)
        addAll(pileFacts)
        add(grass)
        -- 柵の外の木と、野原の向こうの林。どちらも同じ姿なら一つの文にする（「柵の外の木も野原の向こうの林も濃い緑に茂っている」）
        local okOut, outFact, outStage = pcall(textHooks.outsideTreesWindow)
        if not okOut then outFact, outStage = nil, nil end
        local farFacts = fruitHooks.farWindow and fruitHooks.farWindow() or {}
        local forest = farFacts[1]
        if outFact and forest and forest.topic == "野原の向こうの林は" then
            local st = fruitHooks.leafStage(0)
            if (outStage == "rime" and sky.RimeIce == true) or (outStage == st and st ~= 0 and sky.RimeIce ~= true) then
                forest.topic = "柵の外の木も野原の向こうの林も"
                outFact = nil
            end
        end
        add(outFact)
        addAll(farFacts)
    end

    -- 雪の上の足あと（自分の跡と、雪をかぶって薄くなった跡は書かない）
    local man = snowmanBase()
    local loop, inside, field, big = false, false, false, false
    for _, t in pairs(tracks) do
        -- 窓から見えない所（家の横・裏）の足あとは書かない（2026-12-22: 本番の庭を写して見たら、家の横の野原の足あとを書いていた）
        if t.maker ~= "self" and t.fill < 0.5 and t.part.Parent and textHooks.placeOf(t.part) then
            if t.maker == "bear" then
                big = true
            elseif t.maker == "hare" then
                field = true
            else
                inside = true
                if man and t.note and string.find(t.note, "雪だるまのまわり", 1, true) then loop = true end
            end
        end
    end
    -- 夜は、雪の白さ・軒のつらら・火・蛍のほかは、暗くて窓からは見分けられない（足あと・雪だるま・バケツ・餌台は書かない）
    if not seen then
        big, inside, field, loop = false, false, false, false
    end
    -- 大きな足あと（まれな訪れ）は、ほかの足あとと違うので、替わったところ。主の名前は書かない
    if big then
        add(F(2, "field", "柵の向こうの野原の雪には", "大きな足あとが続いている", "大きな足あとが続き"))
    end

    -- 軒のつらら（小さなつららができたところは替わったところ。下がっている間は、静かにある物）
    local longest = 0
    for _, row in pairs(rows) do
        for i = 1, ROW_SLOTS do
            local v = row.len[i] or 0
            if v > longest then longest = v end
        end
    end
    if longest >= ICICLE_PICK_MIN then
        add(F(4, "yard", "軒には", "つららが下がっている", "つららが下がり"))
    elseif longest >= ICICLE_MIN then
        add(F(2, "yard", "軒には", "小さなつららができている", "小さなつららができ"))
    end

    -- 足あと（雪だるまのまわりをひと回りしている跡は、雪だるまの一文に入れる）
    -- 柵の中と柵の外の両方に跡があれば、両方書く（大きな足あとの文を出したときは、野原の足あとの文は重ねない）
    if inside and not loop then
        add(F(4, "yard", "雪の上には", "小さな足あとが続いている", "小さな足あとが続き"))
    end
    if field and not big then
        add(F(4, "field", "柵の向こうの野原の雪には", "足あとが続いている", "足あとが続き"))
    end

    -- 雪だるま（作ったときの大きさが分かるものは、どのくらい小さくなったかも。まわりの足あともここに）
    -- 窓から見えない所（家の横・裏）の雪だるまは書かない。柵の外なら「柵の外の野原の」（Codex 5 巡目）
    local manWhere = man and textHooks.placeOf(man) or nil
    if seen and man and outside(man) and manWhere then
        local built = tonumber(man:GetAttribute("BuiltD"))
        local ratio = built and built > 0 and man.Size.X / built or 1
        local here = manWhere == "field" and "柵の外の野原" or "庭"
        local topic, state, stateCont
        if ratio < 0.7 then
            topic, state, stateCont = here .. "の雪だるまは", "作ったときよりずいぶん小さくなっている", "作ったときよりずいぶん小さくなっていて"
        elseif ratio < 0.9 then
            topic, state, stateCont = here .. "の雪だるまは", "作ったときより少し小さくなっている", "作ったときより少し小さくなっていて"
        else
            topic, state, stateCont = here .. "には", "雪だるまが立っている", "雪だるまが立っていて"
        end
        if loop then
            add(F(4, "yard", topic, stateCont .. "、まわりを小さな足あとがひと回りしている"))
        else
            add(F(4, "yard", topic, state, stateCont))
        end
    elseif loop then
        add(F(4, "yard", "雪の上には", "小さな足あとが続いている", "小さな足あとが続き"))
    end

    -- 置いたままの物・餌台・バケツ・巣箱・柚子の木・池・花壇の芽やつぼみ・雪や霜をかぶった物（夜は暗くて見分けられない）
    if seen then
        addAll(textHooks.thingsWindow(sky, feederTaken, facts))
    end

    -- 花と畑（夜は暗くて見えない）。花壇の花に蝶が来ていれば、蝶の一文（動いている物）にまとめる
    if seen then
        local bedKinds, bedSeen = {}, {}
        if sky.FlowerStage == 3 and sky.FlowersHidden ~= true then
            for _, bed in ipairs(partsWithRole("FlowerBed", function(b) return b:GetAttribute("AtHome") ~= true end)) do
                local kind = fruitHooks.FLOWER_KIND_JA and fruitHooks.FLOWER_KIND_JA[bed:GetAttribute("FlowerKind")] or "花"
                if not bedSeen[kind] then
                    bedSeen[kind] = true
                    table.insert(bedKinds, kind)
                end
            end
        end
        if butterfly then
            local kind = sky.FlowerStage == 3 and (fruitHooks.FLOWER_KIND_JA and fruitHooks.FLOWER_KIND_JA[butterfly.bed:GetAttribute("FlowerKind")] or "花") or "花"
            add(F(1, "plants", "花壇の" .. kind .. "には", butterfly.far .. "が来ている"))
            -- ほかの花壇に、違う花が咲いていれば、それも書く
            local others = {}
            for _, k in ipairs(bedKinds) do
                if k ~= kind then table.insert(others, k) end
            end
            if #others > 0 then
                local what = table.concat(others, "と")
                add(F(4, "plants", "花壇には", what .. "も咲いている", what .. "も咲き"))
            end
        elseif #bedKinds > 0 then
            local what = table.concat(bedKinds, "と")
            add(F(4, "plants", "花壇には", what .. "が咲いている", what .. "が咲き"))
        end
        if fruitHooks.sunflowerWindow then add(fruitHooks.sunflowerWindow()) end
        if fruitHooks.fieldWindow then addAll(fruitHooks.fieldWindow()) end
    end

    return textHooks.windowCompose(facts)
end

local pendingFrom = nil -- 物を戻し終える前に来た区切りは、戻し終えてからまとめて進める
snowHooks.winterStep = function(from, to)
    if not objectsLoaded then
        pendingFrom = pendingFrom or from
        return
    end
    if pendingFrom then
        from = math.min(from, pendingFrom)
        pendingFrom = nil
    end
    if to <= from then return end
    local items = snowHooks.weatherLog or {}
    for i, rec in ipairs(items) do
        local t0 = tonumber(rec.t)
        if t0 then
            local nextT = items[i + 1] and tonumber(items[i + 1].t) or math.huge
            local a = math.max(from, t0)
            local b = math.min(to, nextT, t0 + 3 * 3600)
            while a < b do -- 日の高さが変わるので、30分ずつ区切る
                local e = math.min(b, a + 1800)
                applySpan(rec, a, e)
                a = e
            end
        end
    end
    stepTracks(from, to)
    stepVisitors(from, to)
    burnOut(to)
    refreshAll()
end

-- 歩いた跡を残す・投げたつららを見張る
local lastWalkTick = 0
RunService.Heartbeat:Connect(function()
    local now = os.clock()
    for _, t in ipairs(thrownBlocks) do
        if iceObjects[t.block] == "Icicle" and not icicleFlying[t.block] then
            icicleFlying[t.block] = now
        end
    end
    if now - lastWalkTick < 0.1 then return end
    lastWalkTick = now
    local ok, err = pcall(stepWalking)
    if not ok and not snowHooks.walkErrorSaid then
        snowHooks.walkErrorSaid = true
        textHooks.problem("TracksError", tostring(err))
    end
end)

-- 説明の文と火の消える時刻は、時間の区切りを待たずにときどき見直す。雪が無くなったら足あとも消す
task.spawn(function()
    while true do
        task.wait(5)
        pcall(function()
            burnOut(os.time())
            refreshAll()
            local w = knownWeather()
            if w and (tonumber(w.snow_depth_cm) or 0) < 1 and next(tracks) ~= nil then
                clearTracks()
            end
        end)
    end
end)

----------------------------------------------------------------------------
-- 残す・戻す（保存庫の "objects"）
----------------------------------------------------------------------------
objectKinds.Bucket = {
    create = function(item, pos) return createBucket(item.name, pos) end,
    extra = function(part, item)
        item.water = part:GetAttribute("Water") == true
        item.cold = round(bucketCold[part] or 0, 1)
        item.rain = bucketRain[part] or 0 -- 丸めない（丸めると、起動し直しで段階の境目をまたぐことがある。Codex 1 巡目）
        item.fromRain = part:GetAttribute("FromRain") == true
    end,
    restore = function(part, item)
        part:SetAttribute("Water", item.water == true)
        bucketCold[part] = item.water == true and clampValue(tonumber(item.cold) or 0, 0, COLD_MAX) or nil
        -- 残した量をそのまま戻す（0 より多く 1 未満のときだけ。Codex 2 巡目）
        local rain = item.water ~= true and tonumber(item.rain) or 0
        bucketRain[part] = rain > 0 and rain < 1 and rain or nil
        setAttr(part, "FromRain", item.water == true and item.fromRain == true)
        refreshIce(part)
    end,
}
objectKinds.Candle = {
    create = function(item, pos) return createCandle(item.name, pos) end,
    extra = function(part, item)
        item.lit = isLit(part)
        item.litAt = litAt[part]
    end,
    restore = function(part, item)
        setLit(part, item.lit == true, tonumber(item.litAt))
    end,
}
objectKinds.IceLantern = {
    create = function(item, pos)
        local d = item.size and tonumber(item.size[1]) or LANTERN_START
        return createLantern(item.name, pos, clampValue(d, LANTERN_MIN, LANTERN_START))
    end,
    extra = function(part, item)
        item.candle = part:GetAttribute("HasCandle") == true
        item.lit = isLit(part)
        item.litAt = litAt[part]
    end,
    restore = function(part, item)
        part:SetAttribute("HasCandle", item.candle == true)
        setLit(part, item.candle == true and item.lit == true, tonumber(item.litAt))
    end,
}
objectKinds.Icicle = {
    create = function(item, pos)
        local len = item.size and tonumber(item.size[2]) or 0.5
        return createIcicle(item.name, pos, clampValue(len, ICICLE_MIN, ICICLE_MAX))
    end,
}

objectsExtra.winter = {
    save = function()
        local out = { icicles = {}, tracks = {} }
        for side, row in pairs(rows) do
            local list = {}
            for i = 1, ROW_SLOTS do list[i] = round(row.len[i] or 0, 2) end
            out.icicles[side] = list
        end
        local names = {}
        for name in pairs(tracks) do table.insert(names, name) end
        table.sort(names)
        for _, name in ipairs(names) do
            local t = tracks[name]
            if #t.pts >= 2 then
                table.insert(out.tracks, { n = name, m = t.maker, f = round(t.fill, 2), t = t.madeAt, p = pointsText(t.pts), note = t.note })
            end
        end
        return out
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        if type(v.icicles) == "table" then
            for side, row in pairs(rows) do
                local list = v.icicles[side]
                if type(list) == "table" then
                    for i = 1, ROW_SLOTS do
                        row.len[i] = clampValue(tonumber(list[i]) or 0, 0, ICICLE_MAX)
                    end
                    refreshRow(row)
                end
            end
        end
        if type(v.tracks) == "table" then
            for _, it in ipairs(v.tracks) do
                local pts = {}
                for xs, zs in string.gmatch(tostring(it.p or ""), "(-?[%d%.]+),(-?[%d%.]+)") do
                    table.insert(pts, { tonumber(xs), tonumber(zs) })
                end
                if #pts >= 2 and type(it.n) == "string" and not tracks[it.n] then
                    addTrack(SHAPE_JA[it.m] and it.m or "self", pts, tonumber(it.t) or os.time(), tonumber(it.f) or 0,
                        type(it.note) == "string" and it.note or nil, it.n)
                end
            end
        end
    end,
}

----------------------------------------------------------------------------
-- 結果の日本語の文（この節の行動の分。ほかは元の文のまま）
----------------------------------------------------------------------------
local baseText = resultText
resultText = function(player, code)
    if type(code) == "string" then
        local c = {}
        for piece in string.gmatch(code .. ":", "([^:]*):") do table.insert(c, piece) end
        local head, a1, a2, a3 = c[1], c[2], c[3], c[4]
        local notFound = "という名前の物は、庭の中に見つかりませんでした。庭の物の名前で指してみてください（例: {\"name\": \"Bucket_1\"}）。"
        if head == "ScoopDone" then
            return tostring(a1) .. " に池の水を汲みました。外に置いておくと、冷え込んだときに外側から凍っていきます。"
        end
        if head == "ScoopWalking" then return "池のそばまで歩いています。" end
        if head == "ScoopFailed" then
            if a1 == "NoBucket" then
                return "バケツを手に持ってから、Scoop を送ってみてください。バケツは物置にあります（例: {\"do\": \"TakeOut\", \"what\": \"Bucket\"}）。"
            end
            if a1 == "Full" then
                if a3 == "shell" then
                    return tostring(a2) .. " は外側が凍って、氷の殻ができています。Unmold で型から出せます。"
                end
                return tostring(a2) .. " には、もう水が入っています。外に置いておくと、冷え込んだときに外側から凍っていきます。"
            end
            if a1 == "OutOfRange" then return "池のそばまで行けませんでした。MoveTo で Pond に近づいてから、もう一度送ってみてください。" end
            if a1 == "NoPond" then return "池が見つかりませんでした。柚月のせいではありません。ご主人様に伝えておきますね。" end
            return "うまく水を汲めませんでした。柚月のせいではありません。もう一度送ってみてください。"
        end
        if head == "UnmoldDone" then
            return tostring(a2) .. " を型から出して、氷の殻（" .. tostring(a1) .. "）ができました。ろうそくを持って {\"do\": \"Place\", \"on\": \""
                .. tostring(a1) .. "\"} で置くと、中に入って灯ります。ろうそくは物置にあります。"
        end
        if head == "UnmoldWalking" then return "バケツのそばまで歩いています。" end
        if head == "UnmoldFailed" then
            if a1 == "NoSuchName" then return "「" .. tostring(a2) .. "」" .. notFound end
            if a1 == "NotBucket" then return tostring(a2) .. " はバケツではないので、型から出す氷がありませんでした。Unmold は、外側の凍ったバケツ（Bucket_…）に使えます。" end
            if a1 == "NoBucket" then
                return "庭にバケツが出ていませんでした。バケツは物置にあります（例: {\"do\": \"TakeOut\", \"what\": \"Bucket\"}）。Scoop で池の水を汲んで外に置いておくと、冷え込んだときに凍ります。"
            end
            if a1 == "Empty" then
                return tostring(a2) .. " は空でした。持って Scoop を送ると池の水を汲めます。外に置いておくと、冷え込んだときに外側から凍っていきます。"
            end
            if a1 == "Rain" then
                return tostring(a2) .. " には、雨水がたまっているところです。いっぱいになるか、持って Scoop で池の水を足すと、冷え込んだときに外側から凍っていきます。"
            end
            if a1 == "NotFrozen" then
                if a3 == "thin" then
                    return tostring(a2) .. " は、表面に薄い氷が張ったところです。氷点下の時間がもうしばらく続くと、外側が殻になります。"
                end
                return tostring(a2) .. " の水は、まだ凍っていません。氷点下の時間が続くと、外側から凍っていきます。"
            end
            if a1 == "Holding" then
                return "いまは " .. tostring(a2) .. " を持っています。Place で置いてから、もう一度 Unmold を送ってみてください。"
            end
            if a1 == "OutOfRange" then return tostring(a2) .. " のそばまで行けませんでした。MoveTo で近づいてから、もう一度送ってみてください。" end
            return "うまく型から出せませんでした。柚月のせいではありません。もう一度送ってみてください。"
        end
        if head == "LightDone" then
            if a2 == "Already" then return tostring(a1) .. " の火は、もう灯っています。" end
            return tostring(a1) .. " に火を灯しました。"
        end
        if head == "LightWalking" then return "そばまで歩いています。" end
        if head == "LightFailed" then
            if a1 == "NoSuchName" then return "「" .. tostring(a2) .. "」" .. notFound end
            if a1 == "NoCandle" then
                return tostring(a2) .. " には、まだろうそくが入っていません。ろうそくを持って {\"do\": \"Place\", \"on\": \"" .. tostring(a2)
                    .. "\"} で置くと、中に入って灯ります。ろうそくは物置にあります。"
            end
            if a1 == "NotLightable" and string.match(tostring(a2), "^Lamp_%d+$") then
                return tostring(a2) .. " は、暗くなると自分で灯る灯りです。Light は、ろうそく（Candle_…）と、ろうそくの入った氷の殻（IceLantern_…）に使えます。"
            end
            if a1 == "NotLightable" then
                return tostring(a2) .. " は火を灯す物ではありませんでした。Light は、ろうそく（Candle_…）と、ろうそくの入った氷の殻（IceLantern_…）に使えます。"
            end
            if a1 == "NoTarget" then
                return "庭にろうそくが出ていませんでした。ろうそくは物置にあります（例: {\"do\": \"TakeOut\", \"what\": \"Candle\"}）。"
            end
            if a1 == "OutOfRange" then return tostring(a2) .. " のそばまで行けませんでした。MoveTo で近づいてから、もう一度送ってみてください。" end
            return "うまく火を灯せませんでした。柚月のせいではありません。もう一度送ってみてください。"
        end
        if head == "PickupSuccess" and a1 == "Icicle" then
            return "軒のつららを一本折って、手に持ちました（" .. tostring(a2) .. "）。"
        end
        if head == "PickupFailed" and a1 == "NoIcicle" then
            return "いまは、折って取れる長さのつららが下がっていませんでした。冷え込む日が続くと、また伸びてきます。"
        end
        if head == "PlaceSuccess" and a1 == "CandleIn" then
            return "ろうそくを " .. tostring(a2) .. " の中に置きました。火が灯りました。"
        end
        if head == "WinterDebug" then return "（確かめ用）" .. tostring(a1) end
        if head == "AnimalDebug" then return "（確かめ用）" .. string.sub(code, 13) end
        -- 動物を指した行動（「庭に来る動物」の節）
        if a1 == "Animal" and snowHooks.animalText then return snowHooks.animalText(head, a2, a3) end
    end
    return baseText(player, code)
end

----------------------------------------------------------------------------
-- 確かめ用（試しで起動した庭でだけ通る）
----------------------------------------------------------------------------
-- DebugWinter {hours, temp, depth, sunny, snowfall} … その天気が hours 時間続いたことにして進める（snowfall cm の新しい雪も足す）
-- DebugWinter {visit = "fox"} … その動物の足あとを今すぐ残す／{clear = true} … 足あとを全部消す／{burn = true} … 灯してから時間がたったことにする
-- DebugWinter {window = "night"} … 窓から見える文を、その時間帯だったことにして結果に返す
snowHooks.debugWinter = function(player, inputData)
    local d = type(inputData) == "table" and inputData or {}
    if d.clear then
        clearTracks()
        setResult(player, "WinterDebug:cleared")
        return
    end
    if d.burn then
        for part, at in pairs(litAt) do litAt[part] = at - CANDLE_BURN_SECONDS - 60 end
        burnOut(os.time())
        setResult(player, "WinterDebug:burned")
        return
    end
    if type(d.window) == "string" then
        -- 窓から見える文を、その時間帯（"day" / "night" など）だったことにして返す（夜の火の文の確かめ用）
        -- いまの空の値を写して、時間帯だけ差し替える（2026-12-21 から。それまでは時間帯と雪だけの空だった）
        local s = {}
        for k, v in pairs(skyNow or {}) do s[k] = v end
        s.DayPhase = d.window
        -- 遠くが見えるか（"all" / "hills" / "none"）も差し替えられる（遠くの文は skyNow を見るので、その間だけ差し替えて戻す）
        local keepFar = skyNow and skyNow.FarSeen
        if type(d.far) == "string" and skyNow then
            s.FarSeen = d.far
            skyNow.FarSeen = d.far
        end
        local ok, res = pcall(textHooks.window, s)
        if skyNow then skyNow.FarSeen = keepFar end
        setResult(player, "WinterDebug:window:" .. tostring(res))
        return
    end
    if type(d.visit) == "string" then
        local seed = "debug:" .. tostring(d.seed or os.time()) .. ":" .. d.visit
        local ok, res = pcall(visit, d.visit, os.time(), seed, nil)
        setResult(player, "WinterDebug:" .. (ok and (res and res.name or "no path") or ("error " .. tostring(res))))
        return
    end
    local hours = tonumber(d.hours) or 0
    local rec = { temp_c = tonumber(d.temp), snow_depth_cm = tonumber(d.depth) or 0, sunny = d.sunny == true, key = d.sunny == true and "clear" or "cloudy" }
    if type(d.key) == "string" then rec.key = d.key end -- {key = "rain"} などで、雨の間だったことにする（バケツの雨水の確かめ用）
    local now = os.time()
    if d.noon == true then -- 今日の正午だったことにして進める（日の出ている間だけ起きる事を、夜に確かめるため）
        now = math.floor((now + JST_OFFSET) / 86400) * 86400 - JST_OFFSET + 12 * 3600
    end
    local left = hours * 3600
    while left > 0 do
        local span = math.min(left, 1800)
        applySpan(rec, now, now + span)
        left = left - span
    end
    local snowfall = tonumber(d.snowfall) or 0
    local drop = {}
    for name, t in pairs(tracks) do
        t.fill = t.fill + hours / 24 * TRACK_AGE_FADE + snowfall / SNOW_ERASE_CM
        if t.fill >= 1 then table.insert(drop, name) else refreshTrack(t) end
    end
    for _, name in ipairs(drop) do removeTrack(name) end
    refreshAll()
    setResult(player, "WinterDebug:" .. tostring(hours) .. "h")
end
end)()

--------------------------------------------------------------------------------
-- ベンチに腰かける（2026-11-12 カノン「座れるようにする」）
--
-- Sit {name?} … ベンチ（name が無ければ一番近いベンチ）のそばまで歩いて、腰かける。
-- Stand … 立ち上がる。送らなくても、歩く・拾うなどほかの行動をすると、先に立ち上がってからその行動をする
--          （「立ってからでないとできません」という行き止まりを作らない）。
-- 腰かけたまま通るのは Look（見回す）・View・Wait・Stop。
--
-- 体は骨の無い一つの形で曲げられないので、座った姿は別の形（assets/player_sit.glb）を絵の側が描く。
-- ここでは当たり判定の体を座面の上に立たせ、体の属性 Sitting（ベンチの名前。立っている間は空文字）と
-- SitYaw（座っている向き。度）を出すだけ。Look は当たり判定の体を回すので、目の絵はその向きになり、
-- 描かれる体は SitYaw の向きのまま（座ったまま首だけ回して見回す形）。
-- 腰の下がる量 SIT_DROP は、絵の側（renderer/src/index.js の SIT_DROP）と同じ値にする。
--------------------------------------------------------------------------------
;(function()
local SIT_DROP = 2.1 -- 立っているときより、目と持っている物が下がる量（座った形の頭の高さから: 5.0 - 2.91）
local SIT_SLOTS = { 0, -0.7, 0.7 } -- 座面の幅の向きで、腰を下ろす所（真ん中・左右）
local SIT_FORWARD = 0.2 -- 座面の真ん中より、これだけ前に腰を下ろす（スカートの後ろが背もたれに入らず、すねが座面の縁の前に出る位置）
local SIT_REACH = 3.2 -- ベンチの縁からこの距離まで近づいていれば、歩かずに腰かける
local KEEP_SEATED = { Face = true, View = true, Look = true, Wait = true, Stop = true, Sit = true, Stand = true }
local sitting = {} -- player -> { bench, seat（当たり判定の体を置く所）, from（腰かける前に立っていた所） }
snowHooks.sitDrop = SIT_DROP

local function flat(v, fallback)
    local len = math.sqrt(v.X * v.X + v.Z * v.Z)
    if len < 0.001 then return fallback end
    return Vector3.new(v.X / len, 0, v.Z / len)
end

-- ベンチの前（足を下ろす側）。背もたれは部品の +Z の側にある
local function benchFront(bench)
    return flat(bench.CFrame.LookVector, Vector3.new(0, 0, -1))
end

local function setSitting(player, hrp, name, yaw)
    player:SetAttribute("Sitting", name)
    if hrp then
        if yaw then hrp:SetAttribute("SitYaw", yaw) end
        hrp:SetAttribute("Sitting", name)
    end
end

local function place(hrp, pos, dir)
    local d = dir
    if d.Z < 0 and math.abs(d.X) < 0.002 then
        d = Vector3.new(0.002, 0, d.Z) -- ちょうど南（回転なし）だと絵の側へ向きが送られないため（StepOut と同じ）
    end
    hrp.CFrame = CFrame.lookAt(pos, pos + d)
    hrp.AssemblyLinearVelocity = Vector3.new(0, 0, 0)
    hrp.AssemblyAngularVelocity = Vector3.new(0, 0, 0)
end

-- 立ち上がる: 腰かける前に立っていた所へ戻る。腰かけていなければ何もしない
local function standUp(player)
    local st = sitting[player]
    if not st then return false end
    sitting[player] = nil
    local hrp = getHumanoidRootPart(player)
    setSitting(player, hrp, "", nil)
    if hrp then
        place(hrp, st.from, flat(hrp.CFrame.LookVector, Vector3.new(0, 0, -1)))
    end
    return true
end

local function nearestBench(p)
    local best, bestD
    for _, child in ipairs(Workspace:GetChildren()) do
        if child:IsA("BasePart") and child:GetAttribute("RenderRole") == "Bench" then
            local d = (child.Position.X - p.X) ^ 2 + (child.Position.Z - p.Z) ^ 2
            if not bestD or d < bestD then best, bestD = child, d end
        end
    end
    return best
end

-- 座面のその所に、物が載っていないか（体と、手に持っている物は数えない）
local function slotFree(player, bench, x, z, top, right, front)
    local params = RaycastParams.new()
    params.FilterType = Enum.RaycastFilterType.Exclude
    params.FilterDescendantsInstances = { player.Character, heldBlocksByPlayer[player] }
    -- 腰を下ろす所から後ろへ（スカートと手が広がる所）を、細かく上から見る。
    -- 間は、いちばん細い物（つららの 0.2）が斜めに置いてあってもすり抜けない幅
    for back = 0, 4 do
        for side = -5, 5 do
            local off = side * 0.11
            local from = Vector3.new(x + right.X * off - front.X * back * 0.1, top + 3, z + right.Z * off - front.Z * back * 0.1)
            local hit = Workspace:Raycast(from, Vector3.new(0, -3.5, 0), params)
            if hit and hit.Instance ~= bench then return false end
        end
    end
    return true
end

local function sit(player, inputData, walked)
    local hrp = getHumanoidRootPart(player)
    local humanoid = getHumanoid(player)
    if not hrp or not humanoid then
        setResult(player, "SitFailed:NoBody")
        return
    end
    local bench
    if type(inputData) == "table" and inputData.name ~= nil then
        bench = findNamed(inputData.name)
        if not bench then
            setResult(player, "SitFailed:NoSuchName:" .. tostring(inputData.name))
            return
        end
        if bench:GetAttribute("RenderRole") ~= "Bench" then
            setResult(player, "SitFailed:NotSeat:" .. bench.Name)
            return
        end
    else
        bench = nearestBench(hrp.Position)
        if not bench then
            setResult(player, "SitFailed:NoBench")
            return
        end
    end
    local st = sitting[player]
    if st and st.bench == bench then
        setResult(player, "SitDone:" .. bench.Name .. ":Already")
        return
    end
    if st then standUp(player) end

    local p = hrp.Position
    local b = boundsOf({ bench })
    local _, _, _, _, dist = nearestEdge(b, p)
    local front = benchFront(bench)
    local right = flat(bench.CFrame.RightVector, Vector3.new(1, 0, 0))
    if dist > (walked and SIT_REACH + 3 or SIT_REACH) then
        if walked then
            setResult(player, "SitFailed:OutOfRange:" .. bench.Name)
            return
        end
        local d = bench.Size.Z / 2 + PATH_BODY_RADIUS + 0.4
        local goal = Vector3.new(bench.Position.X + front.X * d, p.Y, bench.Position.Z + front.Z * d)
        walkThen(player, "Sit", goal, function() sit(player, inputData, true) end)
        return
    end

    -- まず真ん中、ふさがっていれば左右の近い方から、空いている所を探す
    -- （座った形は両手を座面につくので、真ん中なら両手が肘掛けの内側に収まる）
    local along = (p.X - bench.Position.X) * right.X + (p.Z - bench.Position.Z) * right.Z
    local order = {}
    for _, s in ipairs(SIT_SLOTS) do table.insert(order, s) end
    table.sort(order, function(a, c)
        if (a == 0) ~= (c == 0) then return a == 0 end
        return math.abs(a - along) < math.abs(c - along)
    end)
    local seat
    for _, s in ipairs(order) do
        local x = bench.Position.X + right.X * s + front.X * SIT_FORWARD
        local z = bench.Position.Z + right.Z * s + front.Z * SIT_FORWARD
        if slotFree(player, bench, x, z, b.maxY, right, front) then
            seat = Vector3.new(x, b.maxY + FEET_OFFSET + 0.02, z)
            break
        end
    end
    if not seat then
        setResult(player, "SitFailed:SeatTaken:" .. bench.Name)
        return
    end
    cancelPath(player)
    humanoid:CancelMoveTo()
    sitting[player] = { bench = bench, seat = seat, from = p }
    place(hrp, seat, front)
    setSitting(player, hrp, bench.Name, math.floor(math.deg(atan2Yaw(front.X, front.Z)) + 0.5))
    setResult(player, "SitDone:" .. bench.Name)
end

snowHooks.sit = function(player, inputData) sit(player, inputData, false) end
snowHooks.stand = function(player)
    setResult(player, standUp(player) and "StandDone" or "StandDone:Already")
end

-- ほかの行動が来たら、先に立ち上がる（腰かけたまま通る行動と、確かめ用の行動は除く）
local prevOnInput = snowHooks.onInput
snowHooks.onInput = function(player, inputType)
    if prevOnInput then prevOnInput(player, inputType) end
    if sitting[player] and not KEEP_SEATED[inputType]
        and not (type(inputType) == "string" and string.sub(inputType, 1, 5) == "Debug") then
        standUp(player)
    end
end

Players.PlayerRemoving:Connect(function(player)
    sitting[player] = nil
end)

-- 腰かけている間、当たり判定の体が座面の上でずれたら戻す。ベンチが無くなっていたら、腰かけていない扱いに戻す
local lastSeatCheck = 0
RunService.Heartbeat:Connect(function()
    local now = os.clock()
    if now - lastSeatCheck < 0.2 then return end
    lastSeatCheck = now
    for player, st in pairs(sitting) do
        local hrp = getHumanoidRootPart(player)
        if not hrp or not st.bench.Parent then
            sitting[player] = nil
            setSitting(player, hrp, "", nil)
        else
            local p = hrp.Position
            if (p.X - st.seat.X) ^ 2 + (p.Z - st.seat.Z) ^ 2 > 0.09 or math.abs(p.Y - st.seat.Y) > 0.6 then
                place(hrp, st.seat, flat(hrp.CFrame.LookVector, benchFront(st.bench)))
            end
        end
    end
end)

-- 結果の日本語の文（この節の行動の分。ほかは元の文のまま）
local baseText = resultText
resultText = function(player, code)
    if type(code) == "string" then
        local c = {}
        for piece in string.gmatch(code .. ":", "([^:]*):") do table.insert(c, piece) end
        local head, a1, a2 = c[1], c[2], c[3]
        if head == "SitDone" then
            if a2 == "Already" then return "いまも " .. tostring(a1) .. " に腰かけています。" end
            return tostring(a1) .. " に腰かけました。Look で、腰かけたまま見回せます。歩き出すと、そのまま立ち上がります。"
        end
        if head == "SitWalking" then return "ベンチのそばまで歩いています。" end
        if head == "SitFailed" then
            if a1 == "NoSuchName" then
                return "「" .. tostring(a2) .. "」という名前の物は、庭の中に見つかりませんでした。ベンチの名前で指してみてください（例: {\"do\": \"Sit\", \"name\": \"Bench_1\"}）。"
            end
            if a1 == "NotSeat" then
                return "Sit は、ベンチに腰かける行動です。" .. tostring(a2) .. " ではなく、ベンチの名前で送ってみてください（例: {\"do\": \"Sit\", \"name\": \"Bench_1\"}）。"
            end
            if a1 == "SeatTaken" then
                return tostring(a2) .. " の座面には物が載っていて、腰を下ろす所が空いていませんでした。載っている物を Pickup で持ち上げると、腰かけられます。"
            end
            if a1 == "OutOfRange" then
                return tostring(a2) .. " のそばまで行けませんでした。MoveTo で近づいてから、もう一度送ってみてください。"
            end
            if a1 == "NoBench" then return "庭にベンチが見つかりませんでした。柚月のせいではありません。ご主人様に伝えておきますね。" end
            return "うまく腰かけられませんでした。柚月のせいではありません。もう一度送ってみてください。"
        end
        if head == "StandDone" then
            if a1 == "Already" then return "いまは立っています。" end
            return "立ち上がりました。"
        end
    end
    return baseText(player, code)
end
end)()

-- 体の属性: 持っている物の名前（Holding。持っていなければ空文字）と、足もとの高さ（FeetY。地面が 0）。
-- 観察だけで「何を持っているか」「どの高さに立っているか」が分かるように（2026-11-07 依頼）。
-- position の y は体の中心（地面に立って約 2.6）。足もとは真下に立っている面の高さで、芝生・野原の上は 0
-- （芝生の上面は 0.05・野原は -0.05 だが、説明書の「地面の高さは 0」に合わせる）。跳んでいる間は中心から FEET_OFFSET を引いた値。
-- 小数1桁。変わったときだけ書く
RunService.Heartbeat:Connect(function()
    for _, player in ipairs(Players:GetPlayers()) do
        local held = heldBlocksByPlayer[player]
        local name = (held and held.Parent) and held.Name or ""
        -- 庭からの知らせの番号（NoticeText を書くたびに 1 ずつ増える）。まだ知らせが無いときは 0
        if player:GetAttribute("NoticeId") == nil then
            player:SetAttribute("NoticeId", 0)
        end
        if player:GetAttribute("Holding") ~= name then
            player:SetAttribute("Holding", name)
        end
        local hrp = getHumanoidRootPart(player)
        if hrp then
            -- 向き: FacingDeg は方位（北 0・東 90・南 180・西 270）。北は家の方（z の大きい方）、東は x の小さい方
            -- （空の太陽・月の方位と同じ決まり）。FacingText は八方位と、前へ 5 進んだ所の位置と、目線の上下
            local look = hrp.CFrame.LookVector
            local flat = math.sqrt(look.X * look.X + look.Z * look.Z)
            if flat > 0.01 then
                local deg = math.floor((math.deg(atan2(-look.X, look.Z)) % 360) + 0.5) % 360
                local names = { "北", "北東", "東", "南東", "南", "南西", "西", "北西" }
                local ahead = hrp.Position + Vector3.new(look.X / flat, 0, look.Z / flat) * 5
                local pitch = tonumber(hrp:GetAttribute("LookPitch")) or 0
                local text = names[math.floor((deg + 22.5) / 45) % 8 + 1] .. "を向いています（前へ 5 進んだ所は ["
                    .. round(ahead.X, 1) .. ", 0, " .. round(ahead.Z, 1) .. "]）"
                if pitch <= -3 then
                    text = text .. "。目線は下へ " .. tostring(math.floor(-pitch + 0.5)) .. " 度"
                elseif pitch >= 3 then
                    text = text .. "。目線は上へ " .. tostring(math.floor(pitch + 0.5)) .. " 度"
                end
                if player:GetAttribute("FacingDeg") ~= deg then
                    player:SetAttribute("FacingDeg", deg)
                end
                if player:GetAttribute("FacingText") ~= text then
                    player:SetAttribute("FacingText", text)
                end
            end
            local params = RaycastParams.new()
            params.FilterType = Enum.RaycastFilterType.Exclude
            params.FilterDescendantsInstances = { player.Character, held }
            local hit = Workspace:Raycast(hrp.Position, Vector3.new(0, -(FEET_OFFSET + 0.4), 0), params)
            local y
            if hit and (hit.Instance.Name == "Lawn" or hit.Instance.Name == "Meadow") then
                y = 0
            elseif hit then
                y = hit.Position.Y
            else
                y = hrp.Position.Y - FEET_OFFSET
            end
            local feet = math.floor(y * 10 + 0.5) / 10
            if player:GetAttribute("FeetY") ~= feet then
                player:SetAttribute("FeetY", feet)
            end
        end
    end
end)

-- 投げた物の行方: 投げてから最初に触れた物（地面・体のほかで、当たると止まる物）を知らせる。
-- 先に地面へ落ちたら、落ちた所と、狙った物までの残りの距離を知らせる。投げただけでは当たったか分からず、
-- 弱く当たって跳ね返ると「届かなかった」ように見えるため（2026-11-07 依頼）。5 秒たっても決まらなければ何も言わない
RunService.Heartbeat:Connect(function()
    local flights = snowHooks.flights
    if not flights then return end
    local now = os.clock()
    for block, f in pairs(flights) do
        local text = nil
        local age = now - f.t0
        if not block.Parent or age > 5 or heldBlocksByPlayer[f.player] == block then
            flights[block] = nil
        elseif age > 0.1 then
            local p = block.Position
            local half = math.max(block.Size.X, block.Size.Y, block.Size.Z) / 2
            local op = OverlapParams.new()
            op.FilterType = Enum.RaycastFilterType.Exclude
            op.FilterDescendantsInstances = { block, f.player.Character }
            local hitName = nil
            for _, hit in ipairs(Workspace:GetPartBoundsInRadius(p, half + 0.12, op)) do
                if hit:IsA("BasePart") and hit.CanCollide and not isCharacterPart(hit)
                    and hit.Name ~= "Lawn" and hit.Name ~= "Meadow" then
                    hitName = hit.Name
                    break
                end
            end
            if hitName then
                text = block.Name .. " は " .. hitName .. " に当たりました。"
                if f.target and f.target ~= hitName then
                    text = block.Name .. " は、狙った " .. f.target .. " の手前で " .. hitName .. " に当たりました。"
                end
            elseif p.Y - block.Size.Y / 2 < 0.25 then
                text = block.Name .. " はどこにも当たらずに、[" .. round(p.X, 1) .. ", 0, " .. round(p.Z, 1) .. "] のあたりに落ちました。"
                local t = f.target and findWorkspaceChild(f.target)
                local aim = (t and t.Position) or f.targetPos
                if aim then
                    local d = math.sqrt((aim.X - p.X) ^ 2 + (aim.Z - p.Z) ^ 2)
                    if d >= 0.5 then
                        text = text .. "狙った" .. (t and (" " .. f.target .. " ") or "所") .. "までは、あと " .. round(d, 1) .. " ほどでした。"
                    end
                end
            end
            if text then
                flights[block] = nil
                if f.player.Parent then
                    f.player:SetAttribute("NoticeText", text)
                    f.player:SetAttribute("NoticeId", (tonumber(f.player:GetAttribute("NoticeId")) or 0) + 1)
                end
            end
        end
    end
end)

print("=== Garden ===")
