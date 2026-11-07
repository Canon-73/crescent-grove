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

-- 庭の後ろ（+Z）の家。1棟の切妻で、三角の面と扉が -Z（庭の側）を向く。正面は z = 11
-- 当たり判定は見た目どおり: 壁の箱は軒の高さ 4.6 まで、その上に 47 度の切妻の屋根（くさび2つ）。
-- 屋根の面は renderer の瓦の上面（てっぺん 10.05、1 進むごとに 1.072 下がる）に合わせ、軒の張り出し 0.65 の先（x=±5.35、高さ 4.32）まで
placeStatic("House", Vector3.new(9.4, 4.6, 11.2), Vector3.new(0, 2.3, 16.6), "House", Color3.fromRGB(255, 243, 220))
do
    local roofHalf, roofLow, roofTop, roofLen = 5.35, 4.32, 10.05, 12.1
    for i, side in ipairs({ 1, -1 }) do
        -- くさびは -X の側が高い。+X 側の屋根はそのまま、-X 側は Y 軸まわりに半回転
        local roof = placeStatic("HouseRoof_" .. i, Vector3.new(roofHalf, roofTop - roofLow, roofLen),
            Vector3.new(side * roofHalf / 2, (roofTop + roofLow) / 2, 16.6), "Hidden", Color3.fromRGB(200, 80, 70))
        roof.Shape = Enum.PartType.Wedge
        roof.CFrame = CFrame.new(side * roofHalf / 2, (roofTop + roofLow) / 2, 16.6) * CFrame.Angles(0, side == 1 and 0 or math.pi, 0)
    end
end

-- ポーチの段から庭へ続く飛び石（ポーチは庭から見て左の +X 寄り、x = 2.35。段の下は z = 8.1）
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
fenceLine("FenceBackWest", -20, 10, -8.5, 10)
fenceLine("FenceBackEast", 8.5, 10, 20, 10)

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
    {"Bush_1", -9.5, 8.6}, {"Bush_2", 9.5, 8.6}, {"Bush_3", -18, -8}, {"Bush_4", 18, -10}, {"Bush_5", -6, -22},
}
for _, b in ipairs(bushes) do
    placeStatic(b[1], Vector3.new(2.2, 1.4, 2.2), Vector3.new(b[2], 0.7, b[3]), "Bush", Color3.fromRGB(108, 197, 81))
end

-- 花壇（木枠の箱。花は renderer が名前から決まった並びで描く）
placeStatic("FlowerBed_1", Vector3.new(7, 0.5, 2.2), Vector3.new(-9, 0.25, -4), "FlowerBed", Color3.fromRGB(176, 122, 79))
placeStatic("FlowerBed_2", Vector3.new(7, 0.5, 2.2), Vector3.new(9, 0.25, -4), "FlowerBed", Color3.fromRGB(176, 122, 79))
placeStatic("FlowerBed_3", Vector3.new(2.2, 0.5, 6), Vector3.new(-17, 0.25, -15), "FlowerBed", Color3.fromRGB(176, 122, 79))

-- 池（水面は通り抜ける）
placeStatic("Pond", Vector3.new(9, 0.06, 6.5), Vector3.new(8, 0.03, -16), "Pond", Color3.fromRGB(124, 200, 240), false)

-- ベンチ
placeStatic("Bench_1", Vector3.new(3.2, 0.9, 1.1), Vector3.new(-6, 0.45, -16), "Bench", Color3.fromRGB(200, 140, 90))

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
local PATH_GOAL_SNAP = 3.0 -- 行き先がふさがっているとき、この範囲で一番近い空いた所へ行き先をずらす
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
    for _, part in ipairs(Workspace:GetChildren()) do
        if part:IsA("Part") and part.CanCollide and part ~= held then
            local cf = part.CFrame
            local s = part.Size
            local r, u, l = cf.RightVector, cf.UpVector, cf.LookVector
            local hx = (math.abs(r.X) * s.X + math.abs(u.X) * s.Y + math.abs(l.X) * s.Z) / 2
            local hy = (math.abs(r.Y) * s.X + math.abs(u.Y) * s.Y + math.abs(l.Y) * s.Z) / 2
            local hz = (math.abs(r.Z) * s.X + math.abs(u.Z) * s.Y + math.abs(l.Z) * s.Z) / 2
            local p = part.Position
            if p.Y + hy > feetY + PATH_FLOOR_STEP and p.Y - hy < feetY + PATH_HEAD then
                table.insert(list, { name = part.Name, x0 = p.X - hx, x1 = p.X + hx, z0 = p.Z - hz, z1 = p.Z + hz })
            end
        end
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

    -- 雪玉を雪玉の上に置いても、大きさの釣り合いで雪だるまにならないと分かっているときは、その理由と次の手を文に添える
    if snowHooks.snowmanFit and type(inputData.on) == "string" then
        local fit = snowHooks.snowmanFit(block, findNamed(inputData.on))
        if fit then
            setResult(player, "PlaceSuccess:" .. fit)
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
    if inputData.toward then
        if type(inputData.toward) == "table" then
            target = parsePosition(inputData.toward)
        else
            local part = findNamed(inputData.toward)
            target = part and part.Position or nil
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
        pitch = math.deg(atan2Yaw(target.Y - (pos.Y + 2.0), length))
        pitch = math.max(-60, math.min(45, pitch))
        if math.abs(pitch) < 3 then pitch = 0 end
    end
    hrp:SetAttribute("LookPitch", math.floor(pitch + 0.5))
    setResult(player, "Looked")
end

-- garden_lab: 撮影の見え方を変える。eyes=自分の目／behind=少し後ろの上から／front=前から自分を見る
local CAMERA_VIEWS = { eyes = true, behind = true, front = true }
local function setCameraView(player, inputData)
    local hrp = getHumanoidRootPart(player)
    local mode = type(inputData) == "table" and inputData.mode or nil
    if not hrp or type(mode) ~= "string" or not CAMERA_VIEWS[mode] then
        setResult(player, "ViewFailed:UnknownMode")
        return
    end
    player:SetAttribute("CameraView", mode)
    hrp:SetAttribute("CameraView", mode)
    setResult(player, "View:" .. mode)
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
        MoonVisible = moonAlt > 0.5 and o < 0.7,
        MoonAltitude = round(moonAlt, 1),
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
    "MoonUp", "MoonVisible", "MoonAltitude", "MoonPhaseDeg", "MoonPhase", "MoonIllumination", "StarsVisible",
    "WeatherKey", "WeatherSub", "CloudCover", "WindKmh", "WindDir", "TemperatureC", "Sunshine",
    "SnowDepthCm", "SnowCover", "FlowersHidden", "SnowPlay", "WeatherSource", "WeatherFetchedAt",
    "Text", -- 空の日本語の一行（体の属性では SkyText）
}

local function publishSky()
    skyNow = computeSky()
    if textHooks.sky then
        local ok, text = pcall(textHooks.sky, skyNow)
        skyNow.Text = ok and text or nil
    end
    for _, k in ipairs(SKY_KEYS) do
        if skyNow[k] ~= nil then
            skyMarker:SetAttribute(k, skyNow[k])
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
        if not snowLoaded then
            local ok2, saved = pcall(function() return gardenStore:GetAsync("snow") end)
            if ok2 and type(saved) == "table" then
                restoreSnow(saved)
                snowLoaded = true
                snowDirty = false
            end
        end
        publishSky()
        local now = os.time()
        if snowLoaded and snowHooks.weatherLog then
            meltSnow(snowHooks.meltLossBetween(lastMeltAt, now))
            lastMeltAt = now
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
    createCrate("CR_Step1", s, Vector3.new(7.3, G + s / 2, 16.6 - s - 0.02), density)
    createCrate("CR_Step2a", s, Vector3.new(7.3, G + s / 2, 16.6), density)
    createCrate("CR_Step2b", s, Vector3.new(7.3, G + s * 1.5 + 0.01, 16.6), density)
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
-- 家は軒（x = ±5.35、高さ 4.32）の側からだけ上がれる（正面と裏は屋根のてっぺんまで 10 ある）
local CLIMB_MAX_RISE = 2.0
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
        b = { minX = b.minX, maxX = b.maxX, minY = b.minY, maxY = b.maxY, minZ = 11.2, maxZ = 22.0 }
    end
    local p = hrp.Position
    local feetY = p.Y - FEET_OFFSET
    local nx, nz, ox, oz, dist = nearestEdge(b, p)
    if part.Name == "House" or part.Name == "HouseRoof_1" or part.Name == "HouseRoof_2" then
        local side = (p.X >= 0) and 1 or -1
        nx, nz = side * b.maxX, clampValue(p.Z, b.minZ, b.maxZ)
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
    if rise > CLIMB_MAX_RISE + 0.05 then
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
    humanoid.Jump = true
    local top = Vector3.new(tx, topY, tz)
    local st = { parts = parts, top = top, topY = topY, back = p, startFeet = feetY, at = os.clock(), rise = rise, bounds = b, name = part.Name }
    climbing[player] = st
    -- 跳んで約 0.06 秒後に上の面へ歩き出す（木箱・家の軒で確かめた値。遅らせると縁に当たって届かない）
    local delay = tonumber(inputData._delay) or CLIMB_JUMP_DELAY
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
            if okSig and sig ~= lastObjectsSig then
                local okSave = pcall(function()
                    gardenStore:SetAsync("objects", { items = items, extra = extra, saved_at = os.time() })
                end)
                if okSave then
                    lastObjectsSig = sig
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
    updateTreeFruit()
    local n = 0
    for _ in pairs(fruitsOnTree) do n = n + 1 end
    setResult(player, "DebugFruit:" .. n)
end
-- 模様替え（Relocate）が使う: 木に付いている実・実の付く所・芽の段階の当て直し
fruitHooks.fruitsOnTree = fruitsOnTree
fruitHooks.treeSlots = treeSlots
fruitHooks.applySproutStage = applySproutStage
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
    if string.match(n, "^Boundary") then return "庭の外れ" end
    if n == "Lawn" then return "芝生" end
    if n == "Meadow" then return "野原" end
    return n
end

local function friendlyList(names)
    local seen, out = {}, {}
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
    if head == "Looked" then return "そちらを向きました。" end
    if head == "WaitStarted" then return "待っています。" end
    if head == "WaitDone" then return "待ち終えました。" end
    if head == "ResetAfterFall" then
        return (a1 and a1 ~= "" and a1 or "持っていた物") .. " が庭の外へ落ちたので、" .. tostring(a2 or "庭の中") .. "に戻しておきました。手からは離れています。"
    end
    if head == "BodyReturned" then
        return "体が庭の外へ落ちたので、家の前に戻りました。続けるときは、もう一度行動を送ってください。"
    end
    if head == "SteppedOut" then return "家の前に出ました。" end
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
            local names = friendlyList(namesOf(a2))
            if #names > 0 then
                return joinNames(names) .. " が道をふさいでいて、回り込めませんでした。どれかを Pickup でどかすか、別の場所を指してみてください。"
            end
            return "道がふさがっていて、回り込めませんでした。別の場所を指してみてください。"
        end
        if a1 == "Stuck" then
            local raw = namesOf(a2)
            local back = false
            for _, n in ipairs(raw) do
                if string.match(n, "^FenceBack") or n == "House" or string.match(n, "^HouseRoof_") then back = true end
            end
            if back then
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
        local ja = ({ Block = "積み木", Crate = "木箱", Ball = "ボール" })[tostring(a2)] or "物"
        if head == "TakeOutDone" then
            return "物置から" .. ja .. "（" .. tostring(a1) .. "）を出して、手に持ちました。物置には" .. ja .. "があと " .. tostring(c[4]) .. " 個あります。"
        end
        return tostring(a1) .. " を物置にしまいました。物置の" .. ja .. "は " .. tostring(c[4]) .. " 個になりました。"
    end
    if head == "TakeOutWalking" or head == "PutAwayWalking" then return "物置のそばまで歩いています。" end
    if head == "TakeOutFailed" or head == "PutAwayFailed" then
        if a1 == "Holding" then
            return "いまは " .. (held or "物") .. " を持っています。Place で置くか PutAway で物置にしまってから、出してみてください。"
        end
        if a1 == "UnknownWhat" then
            return "何を出すかが道具に届きませんでした。what に Block（積み木）・Crate（木箱）・Ball（ボール）のどれかを指してみてください（例: {\"what\": \"Block\", \"color\": \"Mint\"}）。"
        end
        if a1 == "Empty" then
            local ja = ({ Block = "積み木", Crate = "木箱", Ball = "ボール" })[tostring(a2)] or "それ"
            return "物置の中に" .. ja .. "は残っていませんでした。庭の" .. ja .. "を Pickup で持って PutAway でしまうと、また出せます。"
        end
        if a1 == "EmptyHands" then return "しまう物を Pickup で持ってから、PutAway を送ってみてください。" end
        if a1 == "NotHolding" then return tostring(a2) .. " はいま手に持っていません。Pickup で持ってから PutAway を送ってみてください。" end
        if a1 == "NotForShed" then return tostring(a2) .. " は物置にしまわない物です。物置にしまえるのは、積み木・木箱・ボールです。" end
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
            return tostring(a2) .. " は、家や柵や地面のような庭の骨組みなので、動かせない作りです。ベンチ・看板・花壇・飛び石・茂み・木・池・芽・物置なら動かせます。"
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
        elseif a1 == "NotCarryable" then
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
        elseif a1 == "SameObject" then
            return "持っている物そのものの上や隣には置けない作りです。別の物を指してみてください。"
        elseif a1 == "Occupied" then
            if a2 == "Body" then
                return "置く所に体が重なっていて、置けませんでした。少し離れた所を指すか、MoveTo で一歩下がってから置いてみてください。"
            end
            if a2 and a2 ~= "" then
                local blocker = findWorkspaceChild(a2)
                if blocker and blocker:GetAttribute("IsPickupObject") then
                    return "そこにはもう " .. a2 .. " があって、置く場所が空いていませんでした。on に " .. a2 .. " を指すと、その上に置けます。"
                end
                return "そこには " .. friendly(a2) .. " があって、置く場所が空いていませんでした。少しずらした所を指すか、beside で物の隣を指してみてください。"
            end
            return "そこはふさがっていて、置けませんでした。少しずらした所を指してみてください。"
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
    if head == "View" then return "見え方を " .. tostring(a1) .. " にしました。" end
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
    local moon = MOON_JA[s.MoonPhase] or ""
    local seen = s.MoonVisible and "空に見えている" or (s.MoonUp and "雲の向こう" or "沈んでいる")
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
        return (SPROUT_JA[part:GetAttribute("SproutStage")] or "柚子の芽。") .. "Relocate で植え替えられる。"
    elseif role == "Tree" then
        if part:GetAttribute("Fruit") == "yuzu" then
            return "柚子の木。季節によって実が付く（夏は青く、秋に色づき、冬は黄色。春は実が無い）。Relocate で植え替えられる（実ごと動く）。"
        end
        return "庭の木。幹には体が当たる。Relocate で植え替えられる。"
    elseif role == "Bush" then
        return "こんもりした茂み。通り抜けられない。Relocate で場所を変えられる。"
    elseif role == "Shed" then
        return snowHooks.shedDescription and snowHooks.shedDescription() or "物置。"
    elseif role == "Bench" then
        return "木のベンチ。上に乗れる（Climb）。Relocate で場所や向きを変えられる。"
    elseif role == "Pond" then
        return "小さな池。水面の上は歩いて通れる。Relocate で場所を変えられる。"
    elseif role == "FlowerBed" then
        return "花壇（木枠の箱）。雪が積もると花は雪に隠れる。Relocate で場所や向きを変えられる。"
    elseif role == "House" then
        return "家。正面と裏は屋根が高くて届かない。横の軒には、木箱を足場にして Climb で上がれる。"
    elseif role == "Sign" then
        return "看板「Crescent Grove」。Relocate で場所や向きを変えられる。"
    elseif role == "PathStone" then
        return "家のポーチへ続く飛び石。Relocate で場所を変えられる。"
    elseif role == "FencePost" or role == "FenceRail" then
        return "庭を囲む柵。柵の外は野原。"
    elseif role == "Lawn" then
        return "柵の内側の芝生。"
    elseif role == "Meadow" then
        return "柵の外に広がる野原。"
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
        if snowHooks.onInput then
            snowHooks.onInput(player, inputType)
        end
        if inputType ~= "View" and inputType ~= "Jump" then
            cancelPending(player)
        end
        if inputType ~= "View" and textHooks.noteInput then
            textHooks.noteInput(player, inputType, inputData)
        end
        -- 目線の上下（Look で見た先の高さ）は、Look・View・Wait のほかの行動をしたら水平に戻す。
        -- 速さで戻すと、MoveTo の歩き終わりの惰性で、並びの次の Look の目線まで戻ってしまうため
        if inputType ~= "Look" and inputType ~= "View" and inputType ~= "Wait" then
            local hrpP = getHumanoidRootPart(player)
            if hrpP and hrpP:GetAttribute("LookPitch") ~= 0 then
                hrpP:SetAttribute("LookPitch", 0)
            end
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
                setResult(player, "MoveToReached")
                return
            end
            local ok, res = walkAlongPath(player, humanoid, goal)
            if ok then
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
        elseif inputType == "StepOut" then
            -- 家から庭へ出る（サテライトの enter が送る）: ポーチの前に、家に背を向けて立つ
            cancelPath(player)
            humanoid:CancelMoveTo()
            local hrp = getHumanoidRootPart(player)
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
        elseif inputType == "Pickup" then
            pickupBlock(player, inputData)
        elseif inputType == "Place" then
            placeBlock(player, inputData)
        elseif inputType == "Throw" then
            throwBlock(player, inputData)
        elseif inputType == "Look" then
            cancelPath(player)
            lookToward(player, inputData)
        elseif inputType == "View" then
            setCameraView(player, inputData)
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
            heldBlock.Position = hrp.Position + HOLD_OFFSET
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
-- 模様替え（Relocate。2026-11-07 カノン「レイアウト変更出来たほうが面白い」）
--------------------------------------------------------------------------------
-- ベンチ・看板・花壇・飛び石・茂み・木（柵の外の木も）・池・芽を、別の場所へ動かす（向きも変えられる）。家と柵と地面は動かせない。
-- 持ち上げて運ぶのではなく模様替えの行動: 体がその物のそばへ歩き、置き先のそばへ歩いてから、物を移す。
-- 置き先にほかの物や体があれば置かず、空いている近くの場所を文で案内する。柚子の木は実ごと動く。
-- 並びは保存庫の "objects" の extra.layout に残る（庭を起動し直しても、柚月が決めた並びのまま）。元に戻す仕組みは作らない。
;(function()
local RELOCATABLE = { Bench = true, Sign = true, FlowerBed = true, PathStone = true, Bush = true, Tree = true, Pond = true, YuzuSprout = true, Shed = true }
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
    for _, hit in ipairs(Workspace:GetPartBoundsInBox(CFrame.new(center) * rot, box, params)) do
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

-- 物を置き先へ移す（体や実もそろえる）
local function place(part, cf)
    part.Anchored = true
    part.CFrame = cf
    if part:GetAttribute("RenderRole") == "YuzuSprout" and fruitHooks.applySproutStage then
        fruitHooks.applySproutStage(part)
    end
    moveRiders(part)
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

-- 並びの保存と戻し（"objects" の extra.layout）。動かせる据え付けの物の、今の x・z・向き
objectsExtra.layout = {
    save = function()
        local out = {}
        for _, part in ipairs(Workspace:GetChildren()) do
            if relocatable(part) and part:GetAttribute("RenderRole") ~= "YuzuSprout" then
                out[part.Name] = { r4(part.Position.X), r4(part.Position.Z), r4(yawOf(part)) }
            end
        end
        return out
    end,
    restore = function(v)
        if type(v) ~= "table" then return end
        for name, p in pairs(v) do
            local part = findWorkspaceChild(name)
            if relocatable(part) and type(p) == "table" and tonumber(p[1]) and tonumber(p[2]) then
                part.CFrame = CFrame.new(tonumber(p[1]), part.Position.Y, tonumber(p[2])) * CFrame.Angles(0, tonumber(p[3]) or 0, 0)
                moveRiders(part)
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
placeStatic("Shed", Vector3.new(3, 2.6, 2.6), Vector3.new(17.5, 1.3, -2), "Shed", Color3.fromRGB(232, 211, 176))

local shedStock = { Block = 24, Crate = 6, Ball = 3 } -- 最初に入っている数
local KIND = { Block = "Block", block = "Block", ["積み木"] = "Block", Crate = "Crate", crate = "Crate", ["木箱"] = "Crate",
    Ball = "Ball", ball = "Ball", ["ボール"] = "Ball" }
local JA = { Block = "積み木", Crate = "木箱", Ball = "ボール" }
local BLOCK_COLORS = { "Pink", "Mint", "Sky", "Cream" }
local colorTurn = 0
local SHED_REACH = 3 -- 物置の縁からこの距離まで近づけば、出し入れできる

snowHooks.shedDescription = function()
    return "物置。中に 積み木 " .. shedStock.Block .. " 個・木箱 " .. shedStock.Crate .. " 個・ボール " .. shedStock.Ball
        .. " 個が入っている。TakeOut で出して手に持つ・PutAway で持っている物をしまう。Relocate で場所を変えられる。"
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

-- しまえる物の種類（積み木・木箱・ボール）。ほかは nil
local function kindOf(part)
    local role = part:GetAttribute("RenderRole")
    if role == "PickupObject" then return "Block" end
    if role == "Crate" then return "Crate" end
    if role == "Ball" then return "Ball" end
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
    if (shedStock[what] or 0) <= 0 then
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
    else
        obj = createBall(nextName("Ball_"), at)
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
    destroyBlock(held) -- 手から離して片付ける（保存庫の物の一覧からも消える）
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
        return { Block = shedStock.Block, Crate = shedStock.Crate, Ball = shedStock.Ball }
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
                    text = text .. "。目線は下へ " .. tostring(-pitch) .. " 度"
                elseif pitch >= 3 then
                    text = text .. "。目線は上へ " .. tostring(pitch) .. " 度"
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
