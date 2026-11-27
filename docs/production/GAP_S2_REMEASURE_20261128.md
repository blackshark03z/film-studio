# S2 gap re-measure 2026-11-28 (Codex gpt-6.1-sol, read-only, main bc00dca0)

Summary: FIXED_ON Q05 Q13 H18 L72; FIXED_FLAG_OFF S12+L17 (line_split_v1), S14 (ambience_lint_v1); OPEN 21 (S: F02 S01 H16 H22 P04 W02 C02 C16 DG-threshold; M: the rest). Note: the earlier table counted F04 and W02 as ON; this audit finds F04 open and W02 open on scale.

Đối chiếu `D:\FilmStudio`, main `bc00dca03e9aee0772258562a9b7a12cf0bc7dde`. POLICY_REF hợp lệ; diff policy đúng 8 dòng Muse. Không ghi file.
Chỉ xác minh code và [world_rules:4–39](D:/FilmStudio/projects/farmer25_s3/story_bible.json:4), không xác nhận dữ liệu authoring hay footage. OPEN bên dưới nêu phần lỗi còn chưa được sửa; S/M/L là quy mô triển khai.

| ID | Status và bằng chứng | Fix nhẹ nhất — chỉ OPEN |
|---|---|---|
| F02 | **OPEN** — treatment vẫn ghi đè điều kiện close-size: [screenplay_compiler.py:1760](D:/FilmStudio/src/muse_studio/core/screenplay_compiler.py:1760). | Giữ điều kiện close-size; WARN nhiều climax close-run. **S** |
| F03 | **OPEN** — curve chỉ lấy các hàng có “climax”: [causal_state.py:478](D:/FilmStudio/src/muse_studio/core/causal_state.py:478). | Dùng charge theo chapter để bias size/rhythm. **M** |
| F04 | **OPEN** — motifs mới được xuất thành prose; thiếu plant/payoff vẫn bỏ qua kiểm tra: [preprod.py:2195](D:/FilmStudio/src/muse_studio/core/preprod.py:2195), [preprod_review.py:556](D:/FilmStudio/src/muse_studio/core/preprod_review.py:556). | Map motif→beat; WARN mapping thiếu. **M** |
| Q05 | **FIXED_ON** — MF có đường ghi graph; consumer đọc adjacency/visibility: [preprod_director.py:579](D:/FilmStudio/src/muse_studio/core/preprod_director.py:579), [location_graph.py:358](D:/FilmStudio/src/muse_studio/core/location_graph.py:358). `model_first_preprod_v1` + `location_graph_v1` ON (:37,:14). | — |
| Q06 | **OPEN** — blocking vẫn gom theo scene_id, chưa tách strand/axis cho intercut: [blocking.py:94](D:/FilmStudio/src/muse_studio/core/blocking.py:94). | Author strand; khóa axis theo scene+strand. **M** |
| Q12 | **OPEN** — state patch chỉ nhận injury/wet/dirty/wardrobe: [preprod_director.py:87](D:/FilmStudio/src/muse_studio/core/preprod_director.py:87). | Thêm emotion_in/out và carry sang persona cue. **M** |
| Q13 | **FIXED_ON** — MF ghi plant/payoff/carrier; compiler carry vai trò vào shot: [preprod_director.py:613](D:/FilmStudio/src/muse_studio/core/preprod_director.py:613), [preprod_carry.py:33](D:/FilmStudio/src/muse_studio/core/preprod_carry.py:33). `model_first_preprod_v1` + `payoff_v1` ON (:37,:19). | — |
| S01 | **OPEN** — chunk schema không hỏi scene_turn; director vẫn fallback peak: [preprod.py:485](D:/FilmStudio/src/muse_studio/core/preprod.py:485), [director_pass.py:730](D:/FilmStudio/src/muse_studio/core/director_pass.py:730). | Yêu cầu, giữ và validate một turn/scene. **S** |
| S11 | **OPEN** — thiếu group shot vẫn chỉ WARN; bridge hai người chưa phủ trường hợp 3+: [blocking.py:651](D:/FilmStudio/src/muse_studio/core/blocking.py:651). | Thêm master/group fill tại finding tương ứng. **M** |
| S12 | **FIXED_FLAG_OFF — `line_split_v1`**; tail thoại được chuyển sang listener: [director_pass.py:2134](D:/FilmStudio/src/muse_studio/core/director_pass.py:2134). s3 không đặt flag. | — |
| S14 | **FIXED_FLAG_OFF — `ambience_lint_v1`**; compiler lọc vocal wording: [screenplay_compiler.py:1441](D:/FilmStudio/src/muse_studio/core/screenplay_compiler.py:1441). s3 không đặt flag. | — |
| H16 | **OPEN** — có carry performance nhưng schema không yêu cầu author: [preprod.py:485](D:/FilmStudio/src/muse_studio/core/preprod.py:485), [preprod.py:1655](D:/FilmStudio/src/muse_studio/core/preprod.py:1655). | Hỏi một performance quan sát được/beat. **S** |
| H18 | **FIXED_ON** về lỗi ép lip-sync ngoài khung — `speaker_off` thay các lip cues bằng offscreen voice: [screenplay_compiler.py:1415](D:/FilmStudio/src/muse_studio/core/screenplay_compiler.py:1415). `blocking_v1` ON (:11); không cần field mang đúng tên `dialogue_route`. | — |
| H22 | **OPEN** — silent trim vẫn chọn short/long bucket hoặc override, không dùng chain-step count: [screenplay_compiler.py:336](D:/FilmStudio/src/muse_studio/core/screenplay_compiler.py:336). | Suy trim từ số bước, clamp bằng giới hạn sẵn có. **S** |
| H24 | **OPEN** phần motivation/practicals — variant chỉ là light text, fallback “time light”: [location_graph.py:340](D:/FilmStudio/src/muse_studio/core/location_graph.py:340). | Author nguồn sáng/practical theo variant, đưa vào prompt và kiểm tra. **M** |
| P04 | **OPEN** — cue vẫn phụ thuộc emotion-word matching: [persona.py:84](D:/FilmStudio/src/muse_studio/core/persona.py:84). | Author emotion rõ ràng rồi resolve cue. **S** |
| W02 | **OPEN** phần scale — đã ghi holder, nhưng prop patch không sửa description; size thiếu chỉ WARN: [preprod_director.py:629](D:/FilmStudio/src/muse_studio/core/preprod_director.py:629), [preprod_review.py:777](D:/FilmStudio/src/muse_studio/core/preprod_review.py:777). | Cho patch description và yêu cầu size words. **S** |
| F12 | **OPEN** — trước generation vẫn chỉ truyền mô tả voice_profile: [screenplay_compiler.py:1141](D:/FilmStudio/src/muse_studio/core/screenplay_compiler.py:1141). | Pin mẫu giọng/nhân vật, truyền qua adapter hỗ trợ audio reference. **M** |
| S05 | **OPEN** — weather vẫn suy từ text/continuity: [take_chaining.py:378](D:/FilmStudio/src/muse_studio/core/take_chaining.py:378). | Author weather theo scene/variant và dùng chung cho plate/video. **M** |
| S21 | **OPEN** — body action vẫn được rate AMBER, chưa có fight-breakdown theo đòn: [preprod.py:1949](D:/FilmStudio/src/muse_studio/core/preprod.py:1949). | Một đòn–phản ứng/shot; yêu cầu model tách beat vi phạm. **M** |
| S22 | **OPEN** — schema props chưa yêu cầu kind/look/state cho xe và động vật: [preprod.py:452](D:/FilmStudio/src/muse_studio/core/preprod.py:452). | Mở rộng ledger hiện có, giữ ID/look/state xuyên scene. **M** |
| C02 | **OPEN** — jump-cut check vẫn so đúng nhãn framing: [director_pass.py:861](D:/FilmStudio/src/muse_studio/core/director_pass.py:861). | Đổi size rõ rệt khi cùng setup/subject cắt liền. **S** |
| C08 | **OPEN** — size_drift đo rendered-versus-planned, chưa kiểm progression giữa shot: [blocking.py:577](D:/FilmStudio/src/muse_studio/core/blocking.py:577). | Thêm quy tắc size sequence theo scene, cho phép exception có chủ ý. **M** |
| C16 | **OPEN** — điều kiện super chưa lọc human/face-free: [master_assembler.py:1293](D:/FilmStudio/src/muse_studio/core/master_assembler.py:1293). | Bỏ non-human, insert và shot không thấy nhân vật. **S** |
| L17 | **FIXED_FLAG_OFF — `line_split_v1`**; chia line theo budget trước render: [director_pass.py:2098](D:/FilmStudio/src/muse_studio/core/director_pass.py:2098). s3 không đặt flag. | — |
| L70 | **OPEN** — take gate đo zoom tương đối từ frame đầu; take bắt đầu sai size rồi giữ nguyên có scale=1: [take_drift.py:122](D:/FilmStudio/src/studio_face/take_drift.py:122), [take_drift.py:192](D:/FilmStudio/src/studio_face/take_drift.py:192). | Đo absolute framing trên vài frame take, WARN so với plan. **M** |
| L72 | **FIXED_ON** — planner đã tạo Medium Two-Shot bridge: [director_pass.py:1960](D:/FilmStudio/src/muse_studio/core/director_pass.py:1960). `blocking_v1` ON (:11); vẫn chịu fill cap tại [director_pass.py:1078](D:/FilmStudio/src/muse_studio/core/director_pass.py:1078). | — |
| DG threshold | **OPEN** — dưới ngưỡng 2 rung vẫn PASS, chưa có WARN band: [take_drift.py:242](D:/FilmStudio/src/studio_face/take_drift.py:242). | WARN 1–<2 rung, giữ nguyên FAIL threshold. **S** |
| N13 | **OPEN** — prop prompt đã object-only, nhưng anchor vẫn cho background nội thất và setting tùy ý: [ref_pack.py:486](D:/FilmStudio/src/muse_studio/core/ref_pack.py:486), [keyframe_composer.py:330](D:/FilmStudio/src/muse_studio/core/keyframe_composer.py:330). | Ép anchor nền trơn; thêm reference-content check. **M** |

VERDICT: NO_HIGH
