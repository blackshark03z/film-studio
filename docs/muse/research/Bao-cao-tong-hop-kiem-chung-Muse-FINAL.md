# Báo cáo tổng hợp kiểm chứng Muse · Bản final

**Mốc hồ sơ 18/11/2026 · Từ các pilot đầu đến R51 · Đã đối chiếu 19 thư mục điều tra**

Muse đã tạo được footage chuyển động và thoại native, nhận một ảnh mở đầu theo từng shot, trả MP4 có thể xác thực và hỗ trợ dựng từ các đoạn nguồn đã chọn. Bản dựng nội bộ *The Spare Jacket* Cut 08 dài **14:31.375**, có 243 cue và hồ sơ đồng bộ. Bản mở rộng còn chờ nghiệm thu sáng tạo.

Các kết quả hỗ trợ quy trình có giám sát theo từng shot. Hồ sơ chưa xác lập năng suất theo **giây footage được chủ dự án duyệt trên mỗi lượt sinh** hoặc khả năng tự hoàn thành phim 25–35 phút đạt yêu cầu hình, tiếng và diễn xuất.

## Cách đọc nhãn

| Nhãn | Ý nghĩa |
| --- | --- |
| **ĐÃ CHỨNG MINH** | Có đầu ra, biên nhận, phép đo hoặc đối chứng trong hồ sơ. Kết luận chỉ áp dụng cho mẫu, giao diện và điều kiện ghi kèm. Kết quả thất bại có bằng chứng cũng mang nhãn này. |
| **CHƯA KIỂM CHỨNG** | Đề xuất, lời Agent tự báo thiếu đối chứng, khả năng được nêu trong tài liệu nhưng chưa chạy, hoặc suy rộng vượt thiết kế thử nghiệm. Một phép đo có thể đã xác nhận trong mẫu trong khi cơ chế giải thích hoặc tính tổng quát vẫn mang nhãn này. |

**Bốn mốc kết quả** gồm nhận MP4 gốc, đạt kiểm tra kỹ thuật, có đoạn ứng viên để dựng và được chủ dự án duyệt. Mỗi mốc có mẫu số riêng. Các tập kiểm tra dùng lại footage giữa nhiều vòng.

**Ba thành phần** gồm Muse Agent điều phối công cụ và file, Muse Image/Video sinh nội dung, và tầng dựng thực hiện QC, EDL, đồng bộ và xuất bản xem. Kết quả ở mỗi thành phần chỉ xác nhận phần việc tương ứng.

## 1. Agent, định dạng đầu vào và luồng giao nhận

| Nhãn | Phát hiện hợp nhất | Hồ sơ |
| --- | --- | --- |
| **ĐÃ CHỨNG MINH** | Orchestrator đã chuyển gói chứa ảnh T0 và prompt tiếng Anh cho Muse, theo dõi mã gửi, nhận MP4 và đối chiếu SHA-256. Gói Alma `fd_welcome` lưu cả đầu vào và kết quả của lượt gốc. Trong gói này các trường `first_frame`, `last_frame`, `references` và `audio_mode` thuộc hợp đồng Orchestrator. Biên nhận của Agent ghi một lệnh sinh dùng prompt văn bản và một ảnh, không kèm mẫu giọng. Gói lưu đủ dữ liệu để đối chiếu SHA đầu vào, prompt và MP4. Audit R29 đối chiếu **27/27** bộ file cục bộ của Cut 07–09 khớp prompt, SHA ảnh, SHA và số byte MP4 với yêu cầu và biên nhận do Agent ghi. Hồ sơ này xác nhận bộ file nhất quán. Chuỗi gọi backend và số lần retry vẫn dựa vào biên nhận Agent. Bộ kiểm schema R29 đạt **12/12 ca mô phỏng cục bộ**. | S01, S03 |
| **ĐÃ CHỨNG MINH** | Schema runtime thu được trong phiên R47 của `media.generate_video` có bốn trường `prompt`, `name`, `output_dir`, `resume_from_snapshot_id`. `prompt` bắt buộc, là mảng có thứ tự với loại `text` hoặc `image`. Schema không công bố trường MP4, audio mẫu, seed, duration, fps, resolution, end frame, keyframe theo thời gian hay quỹ đạo camera. R19 đính kèm được MP4 ở giao diện nhưng lời gọi sinh native báo không hỗ trợ đầu vào video. Mô tả tool giới hạn **6 video thành công/tin nhắn**. Các MP4 thường gặp dài 10 giây, 24 fps. Pilot Valerie từng ghi một đầu ra 4 giây và pilot Character DNA có 14/14 clip dài 10 giây dù yêu cầu 5 giây. | S02, S03, S07, S12 |
| **ĐÃ CHỨNG MINH** | Mô tả runtime ghi công cụ chuyển yêu cầu sang subagent chuyên sinh video để mở rộng prompt. Thứ tự thực tế của các mục ảnh/văn bản đáng lưu trong biên nhận. R34–R35 có trường hợp Agent báo đã xen văn bản gắn vai trò ảnh giữa các ảnh. | S03, S05, S12 |
| **ĐÃ CHỨNG MINH** | Một tin nhắn batch có thể trả nhiều ảnh riêng. R24 nhận 8 ảnh từ 2 yêu cầu, khoảng 129,4 giây. R35 dùng 2 tin nhắn, giới hạn một lần gọi mỗi tin, yêu cầu tổng cộng 8 ảnh và nhận 2 PNG. Schema Agent không có `n/count`. Một mẫu R46 xác nhận ảnh từ CDN là WebP 2048×1152 và file lưu trong workspace là PNG 2048×1152, lớn hơn khoảng 7,87 lần trong ca đó. SoT ghi Muse Image đã tạo ảnh theo nhiều bối cảnh từ chân dung mẫu và trả file chỉnh màu cốc. | S02, S05, S11, S12, S15 |
| **ĐÃ CHỨNG MINH** | R10 lúc chạy chỉ có 4 thông báo hoàn tất và chưa nhận được MP4 mục tiêu. R44 về sau có hai MP4 coffee A/B của R10 để đo. R39B đọc ngay MP4 gốc còn trong workspace, không cần tải lên lại, khớp 2/2 hash frame và 5/5 khoảng freeze với PC. R40 trả MP4 và QC trong cùng lượt theo nhật ký giao diện, trong khoảng quan sát **78,36–93,52 giây**. Hai hash frame mù của MP4 R40 được PC tính lại và khớp. Thứ tự và số lần gọi công cụ trong nội bộ vẫn dựa vào biên nhận Agent. | S02, S08–S10 |
| **ĐÃ CHỨNG MINH** | Ở các lượt được ghi nhận, sidecar dẫn tới bản MP4 gốc, một lần tải mất 0,931 giây và khớp SHA-256 với bản lưu. R47 nhận 2 MP4 trong khoảng **54,6 giây** qua luồng nhận trực tiếp, toàn lượt chat khoảng 63,0 giây. Hai lô 6 MP4 của R48/R49 mất **68,78 / 72,33 giây** đến khi nhận đủ raw. Các số đo dùng mốc gửi–nhận của từng lô, trước kiểm duyệt sáng tạo. | S11–S13 |
| **ĐÃ CHỨNG MINH** | R45 lưu dấu vết Noise/WebSocket, danh mục thành phần VM và trạng thái trước/sau khi dọn trên Muse_Pool_01 ngày 18/11. R46 ghi một lô thử lặp nhận 6/6 shot, tệp bộ nhớ chính vẫn 367 byte và từ sidecar cuối đến khi đóng ZIP mất 26 giây. Bộ đóng gói của dự án lúc kiểm tra truyền ảnh 2048×1152 chưa chuẩn hóa và ghi giờ địa phương vào trường thời gian DOS của ZIP, khiến mốc sửa file hiển thị lệch +7 giờ khi đọc trên VM Linux. | S11 |
| **CHƯA KIỂM CHỨNG** | Số lệnh sinh ảnh thực tế bên dưới batch R24, giới hạn song song bền vững của backend, tốc độ ở mọi phiên, mức đóng góp riêng của từng thay đổi VM vào độ trễ và mức hao token. Model/version thực sự xử lý từng lượt sinh cũng chưa được xác minh nhất quán trong toàn bộ hồ sơ. Hai tab cùng hoàn tất hoặc một batch nhanh là quan sát theo phiên. Báo cáo R45 có các nguyên nhân khả dĩ cho lỗi đính kèm và tiêu tốn token, nhưng thiếu phép cô lập nguyên nhân ở mọi ca. | S02, S05, S11–S12 |
| **ĐÃ CHỨNG MINH** | R37 đo mức giống hướng chuyển động trên cùng nguồn để kiểm công cụ QC. Điểm cosine là **0,9984** khi chỉ chỉnh màu, **0,4070** khi giữ đứng hình từ giây 4 và **−0,7439** khi đảo thứ tự frame. R38 có **19 kiểm thử ngoại tuyến** về request, hình học với tọa độ mô phỏng và quy tắc chọn phương án. | S07 |
| **CHƯA KIỂM CHỨNG** | API công khai chính thức dùng để sinh Muse Video và temporal V2V giữ diễn xuất/âm thanh trên tài khoản dự án. R37–R38 ghi nhận useapi.net và Runway Aleph có bề mặt V2V được tài liệu hóa. Tài liệu lưu ở R38 mô tả `n` cho biến thể trong Meta Muse Image Model API và giao diện phân đoạn/theo dõi của SAM 3.1. Chưa có kiểm chứng inference trên dữ liệu dự án hoặc quyền gọi model trả phí. | S07 |

## 2. Khung hình đầu, ảnh tham chiếu và nối cảnh

### ĐÃ CHỨNG MINH

- **Chuẩn hóa T0 ngang có tác dụng rõ trên các mẫu đã đo.** Từ 183 cặp *The Spare Jacket* có bản ghi chi tiết trong JSON R45, **153/153** ca dùng T0 1280×720 cho MP4 1280×720, PSNR frame 0 trung vị 38,14 dB. R45 báo tổng hợp rộng hơn 189 cặp cục bộ và thêm 18 shot đối chiếu. R46 đo 35/35 clip 1280×720 với trung vị 37,88 dB. Các tập cùng dùng kho footage sản xuất và có thể trùng nguồn. R47B thử song song cùng ảnh gốc và prompt. Ảnh 2048×1152 cho MP4 1248×704 và PSNR 14,36 dB, ảnh chuẩn hóa 1280×720 cho MP4 1280×720 và PSNR 35,43 dB (**+21,07 dB**). Zoom theo chiều cao mặt ở cặp này giảm từ 1,407× xuống 1,113×. [S11, S12]
- **T0 dọc có một cặp đối chứng cùng xu hướng.** R51: 1152×2048 → 704×1248, PSNR 15,19 dB. Nhánh 720×1280 → 720×1280, PSNR 35,50 dB (**+20,31 dB**). Metadata đầu ra của cả cặp ngang và cặp dọc đã được đọc lại bằng ffprobe trong lần tổng hợp. [S12, S14]
- **Ảnh chuẩn kỹ thuật vẫn có thể sai bố cục hoặc trạng thái.** Sau khi R33 đã sinh hai video thử tay–phong bì, phép kiểm hồi cứu xếp cả hai ảnh nguồn vào diện phải chặn trước render vì thiếu biên an toàn và chưa tách rõ tay khỏi đạo cụ. R34 và R35 mỗi vòng có 2 PNG nguyên bản, đều bị chặn trước khi gọi video. Các lỗi chung gồm thiếu khoảng trống trên đầu, tay sát phong bì và thừa cốc. R35 còn có ảnh 2240×1120 lệch tỉ lệ yêu cầu. Các pilot cũ ghi nhận thêm đạo cụ ở đầu clip và sai states sau T0. Trong R48/R46 có một shot dùng nhầm T0 chân dung với prompt ngoại cảnh máy bay, sau đó chuyển đột ngột sang ngoại cảnh tĩnh. Kiểm cả nội dung T0 và kích thước ảnh trước render. [S02, S05, S11, S13]
- **Nối bằng ảnh endpoint khả thi.** R30: snapshot riêng, ảnh T0 ban đầu riêng và snapshot + T0 ban đầu đều cho seam khoảng **10,82–10,87 dB** so với cuối SEED. Dùng ảnh trích đúng frame cuối SEED cho **34,69 dB / SSIM 0,9545**. R31 trích điểm cắt sớm phù hợp hơn, đạt **SSIM 0,97136**. R32 lặp kỹ thuật theo hai nhân vật, đạt seam **0,94892** với Alma và **0,97319** với Malcolm. Tái đo trực tiếp **7 cặp ảnh–frame đầu** từ các ZIP R30–R32 cho cùng kết quả ở độ làm tròn đã công bố. Cả bốn take R32 vẫn trượt hợp đồng nguyên clip. Khi dựng một đoạn `[in, out)`, frame phù hợp để thử nối trực tiếp là `out-1` của đoạn đã chọn. [S04, S05]
- **Snapshot + endpoint có một ứng viên tốt về chuyển động.** R48 thử cùng một đoạn nối. Snapshot riêng đạt **8,93 dB**, ảnh endpoint riêng **36,56 dB**, còn snapshot + endpoint **35,35 dB**. Nhánh kết hợp có tỷ số chuyển động cuối/đầu **0,909**, so với **0,683** và **0,214** của hai nhánh còn lại, và có ít mẫu nhắm mắt hơn trong phép đo. Chất lượng khớp hình tại điểm nối cao nhất trong cặp có ảnh thuộc về nhánh chỉ ảnh. [S13]
- **Hai ảnh trong cùng lượt sinh đã có MP4 thật.** R48_4 dùng hai ảnh có thứ tự, frame đầu đạt **35,41 dB** so với ảnh thứ nhất. Nhân vật có chuyển sang bối cảnh mục tiêu, frame cuối chỉ đạt **8,42 dB** so với ảnh thứ hai. Kết quả xác nhận một ca điều hướng ngữ nghĩa bằng ảnh thứ hai và trực tiếp cho thấy ca này không khóa pixel khung cuối. [S03, S13]

### CHƯA KIỂM CHỨNG

- Khóa tuyệt đối frame đầu/cuối, cấu trúc lưới latent cụ thể, cơ chế bên trong xử lý ảnh thứ hai và quy tắc áp dụng cho mọi kích thước hoặc phiên bản. Kho lưu trước R45 có cả đầu ra 1152×768. Bảng chi tiết R45 cũng có 13 T0 800×450 cho đầu ra 1280×720 với PSNR trung vị 15,51 dB. Chỉ số PSNR/SSIM toàn khung đo độ giống ảnh tại điểm nối. [S02, S11–S14]
- Ưu thế ổn định của snapshot kết hợp ảnh qua nhiều cảnh, nhân vật và lượt lặp, cũng như khả năng giữ trạng thái tay, đạo cụ và diễn xuất qua chuỗi dài. R48 có một clip mỗi nhánh. Kết quả của snapshot không giải thích được riêng từ PSNR. [S04, S13]
- Chỉnh ảnh sinh bằng AI mà bảo toàn nguyên pixel ngoài vùng đạo cụ chưa có xác nhận độc lập. [S02]
- Nhận diện khuôn mặt ổn định 95–100% bằng Character DNA, same-thread hoặc chuỗi ảnh Master→T0→Video. Pilot 14 MP4 ghi trôi mặt dù dùng lại DNA văn bản. KHOIKK03 có tương đồng thị giác ở 4 cảnh với 1 nhân vật, đồng thời có một lần render lại và lỗi mắt, quay đầu, đạo cụ. Độ đồng nhất qua nhiều người và cảnh còn thiếu đánh giá độc lập. [S02]

## 3. Diễn xuất, chuyển động, giọng và thoại

| Nhãn | Phát hiện hợp nhất | Hồ sơ |
| --- | --- | --- |
| **ĐÃ CHỨNG MINH** | Có chuyển động native thực. Biên độ và thời điểm hành động thay đổi khi lặp nguyên ảnh/prompt trong R9. Các ca khác ghi nhận nhắm mắt kéo dài, cúi/quay đầu quá mức, đạo cụ tự đổi trạng thái, tay sai điểm tiếp xúc và camera làm mất vật quan trọng. Ví dụ R25 có đoạn nâng góc phong bì khoảng 3,5–4,5 giây rồi dựng giấy quá cao. R33 thử chuẩn bị trước vị trí tay, nhưng cả hai take vẫn trượt hợp đồng. R36 vẫn sai tay, phong bì hoặc camera ở nguyên take dù tách riêng insert và reaction. | S02, S05, S06, S10 |
| **ĐÃ CHỨNG MINH** | Prompt có thể thay đổi kết quả camera trong điều kiện thử. Có đối chứng KEYS và R26 giữa chỉ dẫn giữ máy và prompt dễ đẩy máy, R40 có một take camera gần cố định. R51 ghi độ phóng đại của mặt **3,932×** với dolly chung chung và **2,574×** với prompt giữ các mốc trong khung. Cả hai vượt mục tiêu đẩy nhẹ. R39 thử ổn định hậu kỳ trên ca zoom/crop nặng và vẫn mất bố cục cần thiết. | S02, S08, S09, S14 |
| **ĐÃ CHỨNG MINH** | R49 trên một T0 cảnh đôi: prompt tối giản sinh 15 từ ngoài kịch bản và face zoom 1,643×. Nhánh mô tả khẳng định theo 5 nhóm chi tiết, Foley nhẹ và yêu cầu không thoại có một take với scale camera lệch 0,19%, ASR 0 từ. Nhánh ràng buộc số học/phủ định cũng giữ camera nhưng chuyển động cuối giảm rõ. R48 có một phép so Foley và im lặng, nhánh Foley giữ chuyển động cuối nhiều hơn nhưng camera bám theo hành động rộng. | S13 |
| **ĐÃ CHỨNG MINH** | Thoại tiếng Anh có thể được sinh đúng chữ và ráp từ MP4 native. R32 ghép **8,5417 giây** thoại Alma từ hai lượt. Bản QC từ ZIP ghi ASR khớp sau chuẩn hóa dấu câu, khoảng ngừng nội bộ tối đa 1 giây và giọng chưa được chủ dự án nghe duyệt. Các ví dụ R47–R49 dùng những câu và điều kiện khác nhau. Có ca 8–13 từ kèm lời loa ngoài kịch bản, hai nhánh 18 từ khớp câu, một ví dụ khoảng 25 từ đủ nội dung và một ví dụ khoảng 42 từ bị nói nhanh rồi mất phần cuối. Các mẫu yêu cầu im lặng vẫn có thể kèm track AAC hoặc có lời tự phát. | S02, S03, S05, S13 |
| **ĐÃ CHỨNG MINH** | R46 quét 43 clip. Trong tập 35 phim hàng không, không có freeze theo ngưỡng của nhóm 29 clip mang nhãn thoại và 2 clip đi bộ. R46 ghi cờ mắt nhắm kéo dài ở **7/31** thuộc nhóm 1280×720 mà JSON đánh dấu có thoại và **4/6** thuộc nhóm phản ứng 1248×704 mà JSON đánh dấu im. Bốn ca có cờ của nhóm thứ hai đều cho câu rõ trong hai lượt ASR offline khi rà lại (mục 7). R46 cũng ghi 5,04% và 15,02% mẫu bị gắn cờ ở hai cửa sổ trước và sau mốc hết lời ước lượng trên 20 clip. | S11 |
| **CHƯA KIỂM CHỨNG** | So sánh mắt nhắm giữa cảnh có thoại và cảnh thật sự im lặng bằng tỷ lệ 7/31 và 4/6. Nhãn đầu vào của nhóm đối chứng không phù hợp với kết quả ASR mới. So sánh trong clip của R46 vẫn là quan sát theo thời điểm. Ảnh hưởng nhân quả của thoại còn mở. | S11, mục 7 |
| **ĐÃ CHỨNG MINH** | Cảnh đôi một người nói đạt cách ly chuyển động môi **41,8×** và **14,5×** ở hai take R50 đối xứng dùng cùng ảnh mở đầu. Một take đối đáp hai lượt có hai giọng, đồng thời người nghe vẫn cử động môi ở nửa sau. Mức cách ly là tỷ số của chỉ số mở môi/hàm lấy mẫu. | S14 |
| **ĐÃ CHỨNG MINH** | Giọng có cặp gần nhau trên phép đo. R33 dùng speaker embedding, Alma R32 giữa hai đoạn **0,8878**, còn so với bản Alma cũ khoảng **0,80**. R50 dùng một phép đo khác: snapshot + T0 cảnh mới cho F0 **193,5 Hz** gần mẫu 189 Hz hơn gọi mới **200,0 Hz**. MFCC so với tham chiếu R47B là **0,9701** so với **0,9658** của gọi mới. So với tham chiếu R48_3, gọi mới đạt **0,9869** và snapshot đạt **0,9797**. Thứ hạng MFCC phụ thuộc vào mẫu tham chiếu. | S05, S14 |
| **ĐÃ CHỨNG MINH** | Có lần sinh bị chặn với mã `public_figure_likeness` trong sidecar R45/R46/R51. R51 ghi một ca gốc bị chặn và một biến thể đồng thời đổi ảnh nền lẫn cách mô tả nhận được MP4. Phép thử đổi cả hai yếu tố cùng lúc, nên chưa tách được tác động của ảnh và câu chữ. Usage được ghi chung cho cả lô. | S11, S14 |
| **CHƯA KIỂM CHỨNG** | Quy tắc cố định về chiều dài câu thoại, trim tự động tại ASR end +0,35 giây, khả năng Foley hoặc thoại trực tiếp ngăn lỗi mắt/camera, và tác dụng phổ quát của prompt 5 nhóm chi tiết. Các nhóm R46 khác loại cảnh, ảnh và độ phân giải. So sánh trước/sau khi hết lời cũng trùng với vị trí khác nhau trong clip. R48–R51 chủ yếu có một take cho mỗi cấu hình. | S11, S13, S14 |
| **CHƯA KIỂM CHỨNG** | Khóa màu giọng bằng snapshot xuyên cảnh, khẩu hình khớp đến từng frame và độ ổn định cảnh hai người nói. ASR, F0, MFCC và speaker embedding đo các khía cạnh riêng. Chưa có ngưỡng voice match được hiệu chuẩn cho toàn dàn diễn viên hoặc nghiệm thu mù trên phim dài. | S05, S14 |
| **CHƯA KIỂM CHỨNG** | Kiến trúc Joint Audio–Video DiT, cách subagent diễn giải từng mệnh lệnh, nơi và thời điểm chính xác bộ lọc likeness chấm hình, khả năng lặp lại biến thể R51 và tương quan quota cho từng lần bị chặn. Metadata AAC mono 24 kHz và video 24 fps mô tả file đầu ra. | S11, S12, S14 |

## 4. Cắt dựng và kiểm định chất lượng

| Nhãn | Phát hiện hợp nhất | Hồ sơ |
| --- | --- | --- |
| **ĐÃ CHỨNG MINH** | `muse.exec` và FFmpeg có thể giải mã, kiểm freeze và cắt đúng đoạn nguồn. R39 xác thực đoạn 24 frame từ frame 24, SSIM trung bình 0,98019 sau mã hóa lại. PC local cắt cửa sổ 24 frame với thời gian trung vị khoảng 0,44 giây qua ba lần thử. Bộ kiểm EDL R39 chặn hash sai, frame trùng/vượt phạm vi và thiếu phê duyệt hoặc audio gốc khi xuất bản. Cắt dựng sử dụng frame đã có. | S08 |
| **ĐÃ CHỨNG MINH** | Dùng SHA và giải mã đầy đủ để xác nhận nguồn. Các phép đo khung đen, freeze và thay đổi kích thước nền hỗ trợ sàng lọc. R36 chọn **5,5 giây ứng viên** gồm insert 1,5 giây trước khi chạm phong bì và reaction 4 giây. Cả hai qua phép kiểm chuyển động dành riêng cho cửa sổ ở R36, dù nguyên take đều bị chặn. R41C thêm ứng viên R40 3 giây và áp cổng camera/freeze, còn **4,5/8,5 giây**. R41C loại riêng đoạn reaction R36 vì vượt giới hạn camera 2% ngay frame 36. Hai cửa sổ còn lại chưa được chủ dự án duyệt. | S06, S08, S09 |
| **ĐÃ CHỨNG MINH** | R42 giữ ngưỡng R41 trên 21 MP4 ngoài tập đặt ngưỡng. Kết quả freeze khớp 21/21 báo cáo cũ. R42 báo zoom nền mạnh ở 15/21 clip, 5 gần cố định và 1 cần xem lại. R42B thử quy tắc camera hai chiều đã sửa trên 11 MP4 khác từ R26/R30 và khớp mô tả báo cáo ở 6/6 mẫu R26. Nhãn này lấy từ phép đo hoặc báo cáo cũ. Camera chủ động di chuyển vẫn có thể đúng brief. | S09 |
| **ĐÃ CHỨNG MINH** | YuNet hỗ trợ đánh dấu có mặt, nguy cơ crop và góc nghiêng. Hai clip profile R43C có **79/80** mốc YuNet phát hiện so với **8/80** MediaPipe. MediaPipe có quyết định mở/nhắm ở **10/47** mẫu mắt có nhãn rõ trong R43, trong đó 1 báo nhắm sai, 37 mẫu còn lại không quyết định. Các nhãn này đến từ một reviewer xem ảnh mẫu. | S10 |
| **ĐÃ CHỨNG MINH** | Hand Landmarker bỏ sót tay, nhất là theo phối cảnh. R44 có 11 clip qua hai đợt thử, gồm 1 clip đối chứng đã dùng ở R43B. Trên 50 ảnh của 5 clip giữ lại ở đợt đầu, detector thấy tay ở **9/30** ảnh thực sự có tay. Phép đo vùng ảnh báo sai 7/20 ảnh không có tay trong nhóm 3 clip đủ điều kiện đối chiếu. Khi chỉnh vùng ảnh rồi thử trên 5 clip mới R44E, báo sai **15/26** ảnh không có tay. Không thể tự chấm điểm tiếp xúc hoặc trạng thái đạo cụ từ tín hiệu này. | S10 |
| **ĐÃ CHỨNG MINH** | Freeze, gần tĩnh và trùng pixel là ba phép đo khác nhau. R44C thấy **0/1.434** cặp frame liền nhau giống hệt pixel, dù FFmpeg vẫn báo freeze ở một số đoạn. Source hash, biến thiên pixel và khoảng chuyển động là lớp kiểm kỹ thuật. Hành động đúng kịch bản, mắt, tay và đạo cụ cần được đánh giá trên chuỗi hình. | S10 |
| **ĐÃ CHỨNG MINH** | Giữ nguyên sample của narration bằng mux PCM đã có đối chứng: KEYS **137 frame / 274.000 mẫu / khoảng 5,708 giây**, PCM giải mã khớp bit. R6 có bản nghiên cứu MKV **102 giây** đối chiếu PCM gốc được báo cáo khớp bit, nhưng chỉ 10,5 giây hình native trong toàn dựng. Cut 08 đo **0 ms lệch âm tăng thêm ở độ phân giải 10 ms** cho 18 đoạn chèn. Ba kết quả dùng các tiêu chí khác nhau. | S01, S02 |
| **CHƯA KIỂM CHỨNG** | Cổng camera theo khoảng mất dấu R44F có tác dụng tổng quát. Nó được đặt sau khi thấy R16 có bốn mốc cuối không đo được và chỉ hạ một ca trong tập R44. R46 chạy thêm trên một tập khác với 0 cờ hạ cấp, chưa đủ đối chứng ca lỗi để khẳng định khả năng bắt lỗi. | S10, S11 |
| **CHƯA KIỂM CHỨNG** | Tự duyệt chính xác face identity, eye-line, diễn xuất, lip-sync, chữ trên đạo cụ hoặc quan hệ tay–vật. Kiểm định còn thiếu nhãn độc lập trên nhiều diễn viên và loại shot. Khả năng giữ PCM bit-exact trên master dài chưa được xác lập, và bản mã hóa lossy cần đánh giá theo đồng bộ và chất lượng nghe. | S01, S02, S08–S11 |

## 5. Tiến độ sản xuất, quota và giới hạn ngoại suy

| Nhãn | Mẫu hoặc kết luận | Hồ sơ |
| --- | --- | --- |
| **ĐÃ CHỨNG MINH** | **Valerie R3:** SoT tổng hợp 9 MP4, 7 PASS, 1 PARTIAL, 1 FAIL theo review nguồn, khoảng **56/60 giây** có thể dựng. **KEYS R1/R2:** Agent báo thiếu coverage đúng ở **1/4**. **Blue Envelope:** EDL 60 giây gồm **37,5 giây covered**, 18,5 giây planned, 4 giây gap. Kết quả 367 PASS thuộc preflight đầu vào. SoT còn ghi sáu mẫu prompt/shot được chủ dự án nhận xét đạt thủ công trong tháng 10, theo từng thử nghiệm và format lúc đó. Các kết quả lịch sử này được dẫn lại qua SoT. Các ledger R42–R44 dẫn được tới mẫu video của R11–R13, R15–R17 và R23–R28, tùy nhóm thử. Những vòng không có mẫu trong các nhóm này được dẫn theo tài liệu lưu, ví dụ R19 qua R37. | S02 |
| **ĐÃ CHỨNG MINH** | **R6–R10:** Bản nghiên cứu 102 giây xác nhận dựng và giữ narration, nhưng 91,5 giây đến từ ảnh tĩnh có chuyển động hậu kỳ. Theo yêu cầu 100% native của R7, phần đó không tính coverage. R8 có 20 giây raw và một đoạn 4 giây chờ review, thiếu coverage để dựng đủ mẫu 30 giây. R9 lặp và nhận 5/5 MP4 nhưng có sai cường độ hoặc nhịp diễn. | S02 |
| **ĐÃ CHỨNG MINH** | **R24–R28:** R29 tổng hợp **21/22 raw MP4**, **0/21** đạt toàn bộ hợp đồng nguyên take của nhóm thử chuyển động. **R32:** 4/4 raw, **13,875 giây ứng viên / 4 lượt = 3,47 giây ứng viên/lượt**, 0 giây được chủ dự án duyệt trong vòng này. **R24 C6:** một lô nhận 6/6 MP4 trong khoảng 138,4 giây nhưng cả 6 trượt hợp đồng nguyên take. | S03, S05, S15 |
| **ĐÃ CHỨNG MINH** | **The Spare Jacket:** hồ sơ R29 ghi 27 shot thoại native, 162,04 giây được chọn vào EDL. Trong hồ sơ dự án, Cut 07 nhận 8/8 yêu cầu, bản dài **13:29.875**. Cut 08 nhận 10/10 yêu cầu, dài **14:31.375**, 243 cue. Mốc **9:08** là bản đã duyệt được dùng làm cơ sở dựng. Cut 07/08 là kết quả giao nhận và dựng nội bộ. Bản mở rộng chưa có nghiệm thu sáng tạo trọn phim. | S01, S03 |
| **ĐÃ CHỨNG MINH** | **Quota Free đã quan sát:** trên Muse_Pool_03, 0 → 2 → 8 → 14 video thành công tương ứng **0% → 5% → 20% → 35%** Usage. R50/R51 tiếp tục lên **50% → 62%** sau 11 video thành công và một ca bị chặn. Riêng R51 có 6 sidecar, trong đó 1 sidecar lỗi và 5 MP4. Các vòng này dùng quota kèm theo, báo cáo ghi 0 chi phí phát sinh. Đây là số đọc hiển thị trên một profile trong kỳ theo dõi. | S12–S14 |
| **CHƯA KIỂM CHỨNG** | Công suất **40 clip/tuần/tài khoản**, 120 clip/tuần từ ba profile, 200 job/ngày, quota cho mọi độ dài/độ phân giải và chính sách tính các lượt lỗi. 40 clip/tuần là phép ngoại suy từ khoảng 2,5 điểm phần trăm/video trong đợt thử. | S02, S12–S14 |
| **CHƯA KIỂM CHỨNG** | Tự động hoàn thành phim 25–35 phút hoặc 200 shot đủ coverage, có QC và chủ dự án duyệt. Mốc **≥4 giây duyệt/lượt** trong R29–R36 là ngưỡng nghiên cứu. Với 200 đoạn cho 30 phút, timeline còn đòi khoảng **9 giây sử dụng/đoạn** nếu mỗi đoạn tương ứng một shot. Hồ sơ ứng viên, tốc độ nhận raw và preflight chưa trả lời năng suất giây duyệt. | S01, S02, S03, S05, S06, S09 |

### Luồng đã có cơ sở để dùng có giám sát

1. Chốt từng beat/câu thoại và ảnh T0. Kiểm mặt, bố cục, hướng nhìn, vùng tay/đạo cụ và khớp nội dung giữa ảnh với prompt. Với định dạng đã thử, chuẩn hóa ngang 1280×720 hoặc dọc 720×1280.
2. Theo dõi lệnh theo mã shot. Thu MP4 gốc và xác nhận SHA, thông số, decode. Khi Agent báo xong nhưng thiếu MP4, đối soát asset và biên nhận trước khi tính thêm một lượt sinh.
3. Kiểm theo loại shot. Dùng camera/freeze và detector để tìm đoạn cần xem. Nghe/xem ở tốc độ thật để chấm thoại, giọng, khẩu hình, mắt, tay, đạo cụ và hành động. Đoạn không theo dõi được giữ ở trạng thái chờ kiểm.
4. Ghi khoảng frame nguồn duy nhất đã chọn trong EDL, dựng theo clock audio/SRT của dự án, đối chiếu bản xuất. Khi hợp đồng yêu cầu footage native 100%, chỉ tính các cửa sổ từ MP4 native và ghi rõ khoảng thiếu coverage.

## 6. Chỉ mục nguồn và phạm vi đã kiểm tra

**Gốc tra cứu** `C:\Users\ADMIN\Documents\Nghiên cứu\Video\Kiểm chứng muse\Luu-tru-bao-cao-cu\`. Toàn bộ báo cáo gốc, ZIP, MP4, ảnh, bảng đo và mã kiểm tra được lưu dưới đây theo cấu trúc cũ. Các tên tệp ở cấp gốc tra trực tiếp trong thư mục này. Các đường dẫn thư mục trong bảng cũng tính từ gốc lưu trữ.

| Mã | Thư mục / hồ sơ | Bằng chứng để truy lại |
| --- | --- | --- |
| S01 | Cấp gốc của kho lưu trữ | `MUSE_ORCHESTRATOR_THE_SPARE_JACKET_PROVE_STABLE_2026-11-17.md` và `ALMA_FD_WELCOME_MUSE_REPLAY_2026-11-17.zip`. Gói Alma chứa ZIP gửi và ZIP trả về với MP4 cùng biên nhận. |
| S02 | Cấp gốc của kho lưu trữ | `MUSE_META_AGENT_VIDEO_CAPABILITY_EVIDENCE_SOT_2026-11-15.md`. Các mục 1–35 chứa pilot trước R29, các mục 36–40 nối lại R45–R51. Nguồn ngoài thư mục được dẫn qua SoT. |
| S03 | `MUSE_R29_TECHNICAL_REQ_RES_AUDIT_20261117/` | `R29_TECHNICAL_REQ_RES_CAPABILITY_MAP_VI.md`. ZIP R29 có `R29_REDACTED_ACTUAL_REQ_RES_27.json`, schema do Agent báo, 12 ca kiểm ngoại tuyến và relay. |
| S04 | Hai thư mục R30 và R31 bên trong R29 | `R30_FINAL_VERDICT_VI.md`, `R31_FINAL_QC_VERDICT_VI.md`. ZIP từng vòng có manifest nhánh, ảnh trích từ video, MP4 và JSON đo frame đầu. |
| S05 | `R32_TWO_ACTOR_EDITORIAL_CHAIN_20261117/` | Báo cáo R32 và addendum giọng. ZIP chứa stage ledger, clip Alma/Malcolm, EDL, ASR và kết quả nối frame đầu. |
| S05 | `R33_SPEAKER_AND_PROP_STATE_20261117/` | Báo cáo R33, `R33_FINAL_VERDICT.json`, số đo speaker embedding, ảnh nguồn, gate T0 và clip thử tay–phong bì trong ZIP. |
| S05 | `R34_WIDE_T0_PREFLIGHT_20261117/` | Báo cáo R34. ZIP chứa hai PNG, biên nhận, thứ tự các mục prompt và kết quả kiểm bố cục. |
| S05 | `R35_BATCH4_GEOMETRY_AUDIT_20261117/` | Báo cáo R35. ZIP chứa hai PNG nguyên bản, nhật ký các lượt batch và `R35_FINAL_GATE_VERDICT.json`. |
| S06 | `R36_INSERT_REACTION_COVERAGE_20261117/` | Báo cáo R36, gate nguyên take, `R36_SOURCE_WINDOW_TECHNICAL_GATE_V2.json` và ZIP chứa EDL 132 frame thử dựng. |
| S07 | `R37_VIDEO_CONDITIONING_CONTROL_AUDIT_20261117/` | Báo cáo R37, ma trận khả năng điều khiển, kế hoạch V2V và đối chứng optical flow trong ZIP. |
| S07 | `R38_META_OFFICIAL_IMAGE_SAM_V2V_ROUTER_20261117/` | Báo cáo R38, ma trận provider, chi phí tại thời điểm ghi nhận và ZIP kết quả 19 phép thử ngoại tuyến. |
| S08 | `R39_ZERO_COST_MUSE_SHELL_20261117/` | Báo cáo và hai ZIP R39/R39B gồm biên nhận edit, mẫu cắt, hash frame mù, đối chứng freeze, bộ kiểm EDL. |
| S08 | `R40_FREE_SAME_TURN_GENERATE_AND_QC_20261117/` | Báo cáo R40, nhật ký thời gian, MP4 gốc, hash frame mù, verdict độc lập và cửa sổ phản ứng 72 frame. |
| S09 | `R41_CLASS_SPECIFIC_FAIL_CLOSED_QC_20261117/` | Báo cáo R41, ba nguồn MP4, camera/freeze, thử YuNet và `R41C_WINDOW_QC_VERDICT.json`. |
| S09 | `R42_HELDOUT_ORIGINAL_VIDEO_QC_20261117/` | Báo cáo R42/R42B, ledger 32 MP4, kết quả camera/freeze theo ca và các ảnh chuỗi khung hình. |
| S10 | `R43_NATIVE_SEMANTIC_EYE_HEAD_PROP_QC_20261117/` | Báo cáo R43, ledger 8 MP4, nhãn mắt/tay khóa trước chạy, số đo chi tiết MediaPipe/YuNet và đối chiếu chuỗi ảnh. |
| S10 | `R44_PROP_ACTION_TEMPORAL_QC_20261118/` | Báo cáo R44, video và nhãn từng đợt, kết quả R44C về trùng pixel, R44E về vùng ảnh và R44F về khoảng camera mất dấu. |
| S11 | `R45_DEEP_WIRE_VM_DIT_AUDIT_AND_CLEANUP_20261118/` | Báo cáo R45, bản ghi chi tiết kích thước/PSNR, đường giao nhận và biên bản VM trước/sau. |
| S11 | `R46_PROSODY_LAW_WEBP_BACKEND_AND_43CLIP_BENCHMARK_20261118/` | Báo cáo R46, JSON về WebP, khôi phục sidecar, tập 35 clip và tập so landmark 43 clip. |
| S12 | `R47_SIGNED_SCHEMA_CAUSAL_AB_AND_55S_STREAM_20261118/` | Báo cáo R47, JSON schema runtime, manifest đầu vào, hai MP4 A/B, nhật ký gửi–nhận và Usage. |
| S13 | `R48_R49_UNIFIED_VIDEO_CONTROL_LAWS_20261118/` | Báo cáo R48–R49, 12 MP4, kết quả từng nhánh, chuỗi ảnh và `R49_WHISPER_WORD_COUNT_CALIBRATION.json`. |
| S14 | `R50_R51_TWOSHOT_VOICELOCK_OTS_AND_9X16_LAWS_20261118/` | Báo cáo R50–R51, 11 MP4, số đo môi/giọng, manifest ảnh, sidecar lỗi, kết quả dolly và khung dọc. |
| S15 | Cấp gốc của kho lưu trữ | Các bản `MUSE_MASTER_CAPABILITY_STATUS_*.md` đến `MUSE_MASTER_CAPABILITY_STATUS_R51_FREE_ONLY_20261118.md`, bảng verdict/CSV, README và `HANDOFF_MUSE_R39B_TO_NEW_CHAT_20261117.md`. Dùng để đối chiếu mốc chuyển trạng thái và truy về vòng cũ. |

**Kiểm tra độc lập khi tổng hợp.** Rà cả 19 thư mục điều tra và các gói lưu ở cấp gốc. Kiểm kê **612 tệp nguồn**, **25 ZIP cấp tệp rời và 3 ZIP lồng**. Kiểm CRC trong cả 28 ZIP và đối chiếu **928 mục SHA trong ZIP cùng 491 mục SHA ở tệp rời**, tất cả khớp manifest tương ứng. Kiểm cấu trúc **669 nội dung văn bản khác SHA** từ Markdown, JSON, JSONL, TXT, CSV và script. Đọc báo cáo, giao thức, ledger và bảng kết quả theo từng vòng để đối chiếu số mẫu, điều kiện thử và mức phê duyệt.

**Kiểm tra media.** 205 mục MP4 trong tệp rời và ZIP quy về **92 tệp khác SHA**, gồm video gốc, bản cắt và preview. ffprobe đọc được metadata và FFmpeg giải mã hết luồng hình cùng luồng tiếng hiện có của **92/92 tệp** mà không báo lỗi. Tái đo 7 điểm nối frame từ ZIP R30–R32, tính lại 2 hash frame R40 và đối chiếu T0, prompt, MP4 trong gói Alma. Đối chiếu thêm chuỗi ảnh R36/R43/R48/R51. Đợt rà lại theo từng MP4 nằm ở mục 7.


## 7. Rà lại diễn xuất và khẩu hình trên 92 MP4

Rà **460 ảnh theo thứ tự thời gian**, 5 ảnh mỗi tệp ở khoảng 2,5%, 25%, 50%, 75% và 95% thời lượng. Quét toàn bộ luồng tiếng hiện có bằng Faster-Whisper base.en và chạy đối chiếu bằng small.en trên 19 tệp. Đo chỉ số jawOpen + 0,5 × mouthFunnel trên 38 tệp bằng MediaPipe Face Landmarker ở 8 mẫu/giây. Các mô hình chạy cục bộ. Tiền tố SHA trong bảng giúp nhận đúng tệp trong kho, gồm cả video gốc và bản cắt thử.

**ĐÃ CHỨNG MINH trong phạm vi kiểm tra**

- Có **81 tệp có luồng tiếng** và **11 tệp không có luồng tiếng**. ASR cơ sở trả chữ ở **35/81** và không trả chữ ở **46/81**. Hai ca chỉ có một từ, 13 và 36, không lặp lại ở lượt chạy thứ hai. Số 35 bao gồm cả các ca còn nghi vấn.
- **Sai nhãn nhóm đối chứng R46.** Cả hai cấu hình ASR ra câu tiếng Anh có nghĩa ở R11 Listener Calm A/B và R13 Eyes Open B/No Eye Mention A (ca **51–54**). Đây cũng là bốn ca R46 báo mắt nhắm kéo dài trong nhóm sáu clip phản ứng được ghi là im. R12 Stable Start, R16 Listener B, R17 Listen Late (ca **62, 65, 67**) và hai nhánh cảnh rộng R28 (ca **48–49**) cũng có câu lặp lại trong hai lượt ASR. Chữ nhận dạng có thể đến từ giọng trong hoặc ngoài hình.
- **Hành động thấy trên ảnh.** Ca 08 cho thấy Malcolm ngẩng về cửa sổ, chuyển sang cỡ cận và mất vùng bàn về cuối. Ca 50/61 cho thấy tay rút khỏi khung khi cốc và bình vẫn còn. Ca 57 cho thấy phong bì dựng cao ở các mốc 7,50 và 9,50 giây. Ca 73 chuyển từ sảnh sang ngồi ở buồng lái.
- **R50 có dấu hiệu sai phân vai khẩu hình ở lượt đáp.** Với ca 82, cửa sổ thoại đầu 0,00–1,98 giây có 16 mẫu mỗi bên, độ lệch chuẩn chỉ số môi/hàm trái/phải khoảng **0,01547 / 0,00071**. Lượt sau detector chỉ bắt được người trái ở 5/32 mốc. Ca 83 trong cửa sổ thoại có **0,00021 / 0,01206** cho trái/phải, với 48 và 40 mẫu mặt. Ca 84 lượt đầu thiên về người phải. Trong cửa sổ lượt đáp 5,05–8,67 giây, cả hai bên đều có biến thiên (**0,00222 / 0,00245**, 29 mẫu mỗi bên), phù hợp với cảnh báo R50 về người nghe cũng cử động miệng. Cần kiểm ở mức từng frame nếu muốn định thời mức trùng hoặc lệch.
- **Lời ngoài nội dung chính.** Hai cấu hình ASR nhận ra câu loa trong ca 69, 71 và 79. Ca 76 có hai câu có nghĩa. Các ca 77–78 cùng cảnh nhưng ASR cơ sở không trả chữ. Ca 88 có ảnh môi hé và cả hai lượt ASR không trả chữ.

**CHƯA KIỂM CHỨNG**

- Nghe trực tiếp toàn bộ video, độ tự nhiên của giọng và diễn xuất liên tục, lệch hình–tiếng theo âm vị hoặc từng frame. Phiên này không nhận đầu vào âm thanh. Đợt rà đã xem chuỗi ảnh theo thời gian và phân tích luồng tiếng bằng ASR trên máy. Mốc ASR là ước lượng, còn MediaPipe chỉ đo chuyển động hình học. Chưa có căn cứ nâng tệp nào lên nhãn đạt khẩu hình toàn đoạn hoặc nghiệm thu diễn xuất.
- Yên tiếng trong tệp có track nhưng ASR không trả chữ, nhất là giọng nhỏ, tiếng thở và âm ngoài hình.

### Kết quả từng tệp

Mọi dòng ghi quan sát hình tại năm mốc mẫu. Cột tiếng ghi kết quả ASR hoặc tình trạng track. Cột khẩu hình áp dụng cho thoại nhìn thấy trên mặt người nói.

| # | MP4 và SHA-256 rút gọn | Diễn xuất hoặc hành động thấy trên ảnh | Tiếng đã đo | Khẩu hình |
| --- | --- | --- | --- | --- |
| 01 | `clip.mp4` · `64f77faa0809` | Alma nghiêng đầu, mỉm cười. Máy siết cỡ, khuôn miệng hiện rõ ở giữa cảnh. | 0.00–8.00s «Grant Foundation. This is Alma. Take your time.…» | Chưa kiểm chứng theo âm vị |
| 02 | `R39_MUSE_VERIFIED_1SECOND_EDIT.mp4` · `ae185746121c` | Trích 1 giây. Từ mắt hạ sang nhấc đầu nhẹ ở cuối. | Không có track tiếng | Không áp dụng |
| 03 | `R39_PC_LOCAL_FFMPEG_24_FRAMES_CONTROL.mp4` · `e0dde35fcbab` | Bản PC đối chứng 1 giây. Giữ cùng nhịp hạ mắt rồi nhấc đầu. | Không có track tiếng | Không áp dụng |
| 04 | `R39_REACTION_STABILIZED_NATIVE_NO_GEN_QC.mp4` · `4792beeed638` | Bản ổn định hậu kỳ vẫn từ trung cảnh sang cận nghiêng, cắt bớt mặt bàn. | Không có track tiếng | Không áp dụng |
| 05 | `R39_VERIFIED_NATIVE_WINDOWS_5P50S_QC_ONLY.mp4` · `5c81d568a804` | Bản ghép từ tay tiến về phong bì sang phản ứng ngẩng nhìn. Chỉ là đoạn dựng. | Không có track tiếng | Không áp dụng |
| 06 | `R39_3S_NATIVE_TEST_SOURCE.mp4` · `6720975ea5e9` | Đoạn 3 giây: mắt hạ, sau đó chuyển hướng lên phía cửa sổ. | Không có track tiếng | Không áp dụng |
| 07 | `R36_INSERT_BYTE_EXACT_NATIVE.mp4` · `4c124029725d` | Tay tiến đến phong bì, nắp giấy nhấc nhẹ. Ba ảnh cuối gần như cùng tư thế. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 08 | `R36_REACTION_BYTE_EXACT_NATIVE.mp4` · `0ae5be28bf99` | Ngẩng nhìn ngang, khuôn mặt lớn dần và mặt bàn mất khỏi khung. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 09 | `R30__R30_A_SNAPSHOT_ONLY.mp4` · `37487bae1807` | Cúi rồi há miệng ở mốc 2,50 giây, sau đó nhìn ra cửa. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 10 | `R30__R30_B_T0_ONLY.mp4` · `98f3c0bf22fe` | Cúi xuống bàn rồi quay gần nghiêng hẳn về phía cửa sổ. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 11 | `R30__R30_C_LASTFRAME_ONLY.mp4` · `882c25c2b548` | Bắt đầu cận nghiêng. Quay xa máy, làm lộ nửa sau đầu ở cuối. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 12 | `R30__R30_D_SNAPSHOT_PLUS_T0.mp4` · `d6eb5a1c26c9` | Chuyển từ nhìn bàn sang nhìn cửa sổ, cỡ hình giữ rộng hơn các nhánh A–C. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 13 | `R30__R30_R30_SEED.mp4` · `f2c2acf746f3` | Mắt hạ rồi ngẩng. Máy ép cận bên mặt rõ về cuối. | 4.72–5.26s «You». Ca một từ, lượt hai không lặp lại | Chưa kiểm chứng theo âm vị |
| 14 | `R30_4WAY_SNAPSHOT_CONDITIONING_QC_ONLY.mp4` · `b9cae1a7cb38` | Bản so sánh bốn nhánh. Thấy rõ khác biệt hướng nhìn và cỡ hình. | Không có track tiếng | Không áp dụng |
| 15 | `R31_NATIVE_ENDPOINT_T72.mp4` · `0d33ad6bed84` | Nối từ góc trung. Quay nhìn ngang và cỡ mặt tăng, phần bàn ra khỏi khung. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 16 | `R31_SEED_T3_CHAIN_6p08S_QC_ONLY.mp4` · `d880150ec3d4` | Bản thử cắt nối. Lần mở sau trở lại tư thế cúi, sau đó ngẩng. | Không có track tiếng | Không áp dụng |
| 17 | `R32__R32_ALMA_STAGE1.mp4` · `e19c72bc3bf5` | Alma đổi ánh mắt và nét cười, cỡ hình gần dần. | 0.43–7.91s «Of course. Start with the first thing you…» | Chưa kiểm chứng theo âm vị |
| 18 | `R32__R32_ALMA_STAGE2.mp4` · `517a919d50d6` | Động tác tay có bút xuất hiện, cỡ hình bó chặt khi nhân vật ngừng nói. | 0.05–3.49s «I'll write it down and we'll work through…» | Chưa kiểm chứng theo âm vị |
| 19 | `R32__R32_MALCOLM_STAGE1.mp4` · `7ace37cc2d08` | Từ nhìn ra xa đến cúi về phong bì. Mốc sau chú trọng tay, đầu bị cắt một phần. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 20 | `R32__R32_MALCOLM_STAGE2.mp4` · `6b656b281eff` | Bắt đầu gần phong bì, mặt bị cắt ở 2,50 giây rồi khung mở và nhân vật ngẩng. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 21 | `R32_ALMA_NATIVE_TWO_SHOT_8.54S_QC_ONLY.mp4` · `a61cfc5c1495` | Bản ghép Alma. Đổi góc đầu nhẹ qua hai lượt, không thấy gián đoạn lớn ở các ảnh mẫu. | 0.43–3.83s «Of course. Start with the first thing you…»<br>4.95–8.03s «I'll write it down and we'll work through…» | Chưa kiểm chứng theo âm vị |
| 22 | `R32_MALCOLM_NATIVE_TWO_SHOT_5.33S_QC_ONLY.mp4` · `c4491c3b0e86` | Bản ghép Malcolm. Đổi hướng nhìn từ cửa sổ xuống phong bì, mốc cuối cắt phần trán. | Không có track tiếng | Không áp dụng |
| 23 | `R33__A_NOT_PRESTAGED.mp4` · `f21576399cba` | Tay và giấy hiện đầu cảnh, sau 5 giây khung cận không còn vùng giấy. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 24 | `R33__B_PRESTAGED.mp4` · `20c36f4f12ad` | Tay đặt gần phong bì ở đầu, mặt và đạo cụ không cùng giữ được trong khung sau đó. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 25 | `R33_PROP_A_VS_B_NATIVE_10S_REVIEW.mp4` · `a12850546b44` | Bản so sánh hai take R33. Cả hai chuyển từ bố cục có bàn sang cận mặt. | Không có track tiếng | Không áp dụng |
| 26 | `R36_INSERT_REACTION_5p50S_NATIVE_QC_NOT_RELEASE.mp4` · `2029b254a76c` | Bản nối insert và reaction. Ngón tay tiến tới rồi cắt sang ngẩng nhìn. | Không có track tiếng | Không áp dụng |
| 27 | `R40_EDITORIAL_CANDIDATE_F084_F156_72FR_3S.mp4` · `807baddab98e` | Đoạn phản ứng 3 giây. Malcolm duy trì hướng nhìn trái với thay đổi nhỏ. | Không có track tiếng | Không áp dụng |
| 28 | `R40_MUSE_ORIGINAL_FROM_BLOB_0.mp4` · `e846d1fd6463` | Cúi, liếc trái ở giữa rồi hạ mắt lại. Bố cục bàn và hậu cảnh tương đối ổn. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 29 | `R24__V01_WIDE.mp4` · `f94041632619` | Toàn cảnh nhân vật đứng. Cúi nhìn giấy, ảnh sau giữ tư thế lâu. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 30 | `R24__V02_MEDIUM.mp4` · `fd9a156e9c4c` | Cúi và đưa tay tới giấy. Ba ảnh cuối gần như cùng bố cục. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 31 | `R24__V03_ENVELOPE.mp4` · `7a6758c20379` | Tay và tay áo đi vào từ trái, nắp phong bì giữ nguyên từ mốc 2,50 giây. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 32 | `R24__V04_TOUCH.mp4` · `27150a446041` | Ngón tay tới giấy rồi đặt cả bàn tay xuống. Không thấy giấy được nhấc. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 33 | `R24__V05_HOLD.mp4` · `b9c95afd3523` | Tay giữ phong bì trước người. Đầu và vai dần đi vào khung. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 34 | `R24__V06_FACE.mp4` · `e442dd452594` | Ngẩng và giữ hướng lên. Các ảnh sau rất ít đổi tư thế. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 35 | `R26__R26_S01_WIDE_A_POSITIVE_SHORT.mp4` · `6beea0834f7b` | Cúi đầu, camera siết dần từ toàn cảnh và mất phần mặt bàn. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 36 | `R26__R26_S01_WIDE_B_DETAILED_CONTROL.mp4` · `83e5267d3b54` | Cúi đầu tương tự nhánh A, nhưng mặt bàn và hai đạo cụ còn thấy ở cuối. | 7.41–7.97s «Okay.». Ca một từ, lượt hai không lặp lại | Chưa kiểm chứng theo âm vị |
| 37 | `R26__R26_S02_MEDIUM_A_POSITIVE_SHORT.mp4` · `c34075543a11` | Bắt đầu trung cảnh, biến thành cận mặt cúi. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 38 | `R26__R26_S02_MEDIUM_B_DETAILED_CONTROL.mp4` · `14d0f12755e8` | Cúi dần, khuôn hình giữ được bàn và cốc nhiều hơn nhánh A. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 39 | `R26__R26_S03_FACE_A_POSITIVE_SHORT.mp4` · `e4bc4380df3d` | Ngẩng mặt, sau đó khung siết sát và mắt có mốc khép. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 40 | `R26__R26_S03_FACE_B_DETAILED_CONTROL.mp4` · `adc31c7d064c` | Liếc trái rồi lại hướng cửa sổ. Cỡ hình ít đổi hơn nhánh A. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 41 | `R27__R27_FACE_WINDOW_TAKE1.mp4` · `88789de57f31` | Ngửa đầu và nhắm mắt ở các mốc sau, từ khoảng 5 giây trở thành cận nghiêng. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 42 | `R27__R27_FACE_WINDOW_TAKE2.mp4` · `b094332dcf3c` | Từ nhìn ngang sang ngửa đầu. Cuối cảnh thấy mắt khép ở cận sát. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 43 | `R27__R27_MEDIUM_GRIEF_TAKE1.mp4` · `eb38e30fde0c` | Nheo mày rồi cúi sâu. Cận cuối cắt phần vai. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 44 | `R27__R27_MEDIUM_GRIEF_TAKE2.mp4` · `a0e21be76615` | Cúi sớm. Từ trung cảnh tới cận mặt, biểu cảm tập trung vào lông mày và môi. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 45 | `R27__R27_WIDE_DOLLY_TAKE1.mp4` · `14d81931aca9` | Tiến máy từ toàn cảnh đứng sang trung/cận khi đầu cúi. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 46 | `R28__R28_FACE_A_SINGLE_T0.mp4` · `b33bf0abd922` | Ngẩng nhanh về cửa sổ, cỡ mặt lớn dần, không còn thấy bàn. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 47 | `R28__R28_FACE_B_T0_AND_T3.mp4` · `9900b0fb25e3` | Ngẩng về cửa sổ. Mắt khép ở mẫu 9,50 giây trong bố cục cận. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 48 | `R28__R28_WIDE_A_SINGLE_T0.mp4` · `509b5bead475` | Toàn cảnh chuyển dần sang trung/cận, nhân vật cúi nhìn. | 5.52–8.00s «I don't know what to do now.» | Chưa kiểm chứng theo âm vị |
| 49 | `R28__R28_WIDE_B_T0_AND_T3.mp4` · `1c3fcee25a2d` | Ban đầu thấy bàn. Về cuối trung/cận như nhánh một ảnh. | 6.35–7.93s «I didn't expect this today.» | Chưa kiểm chứng theo âm vị |
| 50 | `R11__R11_HAND_WITHDRAW_C_NATIVE_ORIGINAL.mp4` · `647d8f012012` | Tay rút sang phải, không thấy tay ở hai ảnh cuối, cốc và bình ở lại. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 51 | `R11__R11_LISTENER_CALM_A_NATIVE_ORIGINAL.mp4` · `6aa8ed3ee638` | Hướng cửa sổ, có mốc mắt khép và miệng hé. | 1.97–3.99s «I just don't know how we're going to…»<br>7.31–8.77s «It's been a lot to take in, hasn't…» | Chưa kiểm chứng theo âm vị |
| 52 | `R11__R11_LISTENER_CALM_B_NATIVE_ORIGINAL.mp4` · `872fa2b58691` | Nheo mắt giữa cảnh, miệng mở tại một số mốc, rồi dịu lại. | 4.11–6.33s «I just don't know if we're making the…» | Chưa kiểm chứng theo âm vị |
| 53 | `R13__R13_LISTEN_EYES_OPEN_B_NATIVE_ORIGINAL.mp4` · `33020841a1bc` | Nhìn ngang, nheo ở 7,50 giây. Khung gần dần. | 6.94–8.72s «Yeah, I understand what you're saying now.» | Chưa kiểm chứng theo âm vị |
| 54 | `R13__R13_LISTEN_NO_EYE_MENTION_A_NATIVE_ORIGINAL.mp4` · `473091a041e8` | Gaze hạ ở 7,50 giây rồi ngẩng nhẹ, miệng hé ở ảnh cuối. | 5.42–7.04s «I know it's not easy, Malcolm.» | Chưa kiểm chứng theo âm vị |
| 55 | `R23__R23_A_SINGLE_BEAT_NATIVE_ORIGINAL.mp4` · `68cd5db9d151` | Xoay nhìn ra vườn rồi quay lại góc nghiêng gần như ban đầu. Cốc ở tay. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 56 | `R23__R23_B_THREE_SHORT_BEATS_NATIVE_ORIGINAL.mp4` · `c3a220223012` | Nhìn ra vườn, cúi về cốc giữa cảnh rồi ngẩng, thấy rõ ba trạng thái. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 57 | `R25__R25_A_BASELINE_T03_NATIVE_ORIGINAL.mp4` · `eb435a8f72d9` | Ngón tay kẹp mép giấy. Ở mốc 7,50 và 9,50 giây phong bì dựng cao. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 58 | `R10__R10_COFFEE_REPEAT_A_ORIGINAL_NATIVE.mp4` · `05149d26fea3` | Dòng cà phê đổ vào cốc rồi ngắt. Bình hạ xuống, tay còn trong khung. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 59 | `R10__R10_COFFEE_REPEAT_B_ORIGINAL_NATIVE.mp4` · `a5a12d143c97` | Dòng ngắt, bình đặt xuống, tay ra khỏi hai ảnh cuối. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 60 | `R12__R12_COFFEE_NEAR_DONE_ORIGINAL_NATIVE.mp4` · `33f6a6e5e55e` | Dòng ngắt sớm hơn cặp R10. Đặt bình xuống và tay còn cạnh cốc. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 61 | `R12__R12_HAND_NEAR_EXIT_ORIGINAL_NATIVE.mp4` · `f2acc68ae589` | Tay rút khỏi khung, hai đạo cụ ở lại. Ảnh cuối gần như giữ nguyên bố cục. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 62 | `R12__R12_LISTENER_STABLE_START_ORIGINAL_NATIVE.mp4` · `a79edad5c885` | Nhìn ngang, có mốc môi mở giữa cảnh và mím môi cuối. | 1.68–5.98s «I remember when we first moved into this…»<br>7.26–8.94s «Things have changed a lot since then.» | Chưa kiểm chứng theo âm vị |
| 63 | `R15__R15_R15_S1_COFFEE_ORIGINAL_NATIVE.mp4` · `6d9a8443c2d1` | Dòng ngắt, bình hạ xuống, tay biến mất khỏi ảnh cuối. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 64 | `R16__R16_COFFEE_A_ORIGINAL_NATIVE.mp4` · `00e293284d92` | Dòng ngắt rồi hạ bình. Mốc cuối đổi bố cục nền rõ so với đầu. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 65 | `R16__R16_LISTENER_B_ORIGINAL_NATIVE.mp4` · `56b9a5dcd6a8` | Có mốc mắt khép, miệng hé, máy siết gần dần. | 4.85–8.77s «I remember when we first moved into this…» | Chưa kiểm chứng theo âm vị |
| 66 | `R17__R17_R15_P2_COFFEE_LATE_ORIGINAL_NATIVE.mp4` · `9c425c7d3294` | Dòng ngắt, bình hạ xuống rồi tay rút, cốc và bình cùng ở lại. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 67 | `R17__R17_R15_P2_LISTEN_LATE_ORIGINAL_NATIVE.mp4` · `2948541b8ad8` | Hướng người giữ gần giống, miệng hé ở các mốc sau. | 4.34–7.86s «I know it's been difficult, but we have…» | Chưa kiểm chứng theo âm vị |
| 68 | `ARM_A_CONTROL_2048x1152.mp4` · `c6ab270a7b4f` | Nâng điện thoại. Ánh sáng bùng từ sau rồi hình siết cận lúc cuối. | 0.02–0.96s «I will, Mum.»<br>2.80–4.34s «142 passengers today.»<br>5.52–7.08s «I'll make you proud.» | Chưa kiểm chứng theo âm vị |
| 69 | `ARM_B_TREATMENT_1280x720.mp4` · `e039e4a3cad9` | Nâng điện thoại. Khung và vùng mặt giữ ổn hơn nhánh A tại các mốc mẫu. | 0.82–4.52s «I will mum, 142 passengers today.»<br>5.54–6.30s «I'll make you proud.»<br>7.84–9.26s «Boarding now at Gate 12.» | Chưa kiểm chứng theo âm vị |
| 70 | `r48-1-lastframe.mp4` · `c7d73d720363` | Đã giữ điện thoại ở đầu. Nhìn nghiêng rồi hạ mắt ở cuối. | 0.00–6.26s «The crew just opened the boarding door mum.…» | Chưa kiểm chứng theo âm vị |
| 71 | `r48-2-snap-text.mp4` · `126e9b0ba211` | Bắt đầu khác góc và chưa áp điện thoại, sau đó đưa lên và giữ. | 0.59–5.69s «The crew just opened the boarding-door mum. I…»<br>7.03–8.75s «Final boarding call at gate 20.» | Chưa kiểm chứng theo âm vị |
| 72 | `r48-3-snap-hybrid.mp4` · `deb075a9e838` | Khớp bố cục mở gần nhánh 70. Nhìn, mỉm cười và vẫn giữ điện thoại ở cuối. | 0.37–2.37s «The crew just opened the boarding door, mum.»<br>5.38–7.40s «I will call you right after we land…» | Chưa kiểm chứng theo âm vị |
| 73 | `r48-4-dual-img.mp4` · `929448df6c92` | Từ gọi điện ở sảnh sang đi rồi ngồi trong buồng lái. Khuôn mặt tối ở giữa. | 0.34–1.64s «All right, see you later» | Chưa kiểm chứng theo âm vị |
| 74 | `r48-5-cockpit-silent.mp4` · `e0b156b28774` | Chạm bảng điều khiển trên cao rồi hạ tay, cuối giữ tay gần bảng thấp. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 75 | `r48-6-cockpit-foley.mp4` · `8760f98bbdb5` | Thao tác trên cao rồi thay đổi vị trí tay. Máy siết cỡ hơn ca 74. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 76 | `r49-1-minimal.mp4` · `67014b7df874` | Hai người cúi nhìn sổ, camera siết cận và mất phần dưới khi tới cuối. | 1.46–4.52s «This is my updated pilot certification credential.»<br>7.43–8.91s «Okay, let me have a look at that.» | Chưa kiểm chứng theo âm vị |
| 77 | `r49-2-affirmative.mp4` · `9624ab206125` | Nhấc sổ mở để cùng nhìn, cả hai còn trong khung, cuối hạ mắt. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 78 | `r49-3-negative-num.mp4` · `ff332e2babe5` | Giơ thẻ, hai người giữ cỡ trung và nhìn nhau qua các mốc cuối. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 79 | `r49-4-speech-08w.mp4` · `99a21898de33` | Đưa điện thoại lên, có nụ cười mạnh và hạ mắt cuối. | 1.49–8.65s «Flight now boarding at gate B-14 Thank you…» | Chưa kiểm chứng theo âm vị |
| 80 | `r49-5-speech-24w.mp4` · `5166f6721915` | Đưa điện thoại lên, môi thay đổi ở nhiều mốc, giữ nụ cười cuối. | 0.00–4.40s «I just finished reviewing the morning weather brief…»<br>5.68–9.42s «142 passengers are counting on us today and…» | Chưa kiểm chứng theo âm vị |
| 81 | `r49-6-speech-42w.mp4` · `714f0f89da03` | Đưa điện thoại lên, môi hoạt động dày trong ảnh mẫu, khép mắt gần cuối. | 0.00–3.46s «I just finished walking around the aircraft and…»<br>3.46–5.50s «our first officer at Gate B14 Mom.»<br>5.92–9.70s «Every system on this Boeing 737 is green,…» | Chưa kiểm chứng theo âm vị |
| 82 | `r50-1-twoshot-left.mp4` · `b65038d2fff9` | Người trái có nhiều mẫu môi đổi trạng thái. Người phải nhìn đối diện. | 0.00–1.98s «Look at my dispatch release, Miss Davis.»<br>4.06–8.04s «Flight 1128 to Atlanta is officially under my…» | Có tín hiệu người trái ở lượt đầu, lượt sau thiếu mẫu mặt |
| 83 | `r50-2-twoshot-right.mp4` · `e76af02b255f` | Người phải có nhiều mẫu mở môi. Cuối clip mặt cô ở sát mép phải. | 0.08–6.06s «Captain Henderson is listed on my cruise sheet…» | Có tín hiệu người phải trong cửa sổ thoại |
| 84 | `r50-3-twoshot-ab-turn.mp4` · `d830f8a9ad32` | Nửa đầu người phải có mẫu mở miệng, nửa sau người trái và đôi lúc cả người phải hé môi. | 0.00–2.44s «Who authorised this crew change at 6 in…»<br>5.05–8.67s «Operations Control updated the Master Flight release 20…» | Báo động phân vai ở lượt đáp |
| 85 | `r50-4-voice-cut-base.mp4` · `5383204da4d8` | Nói trong buồng lái. Mẫu cuối quay nhẹ, viền khung dần siết. | 0.00–5.68s «Flight deck pre-flight check is complete, first officer.…»<br>5.68–8.66s «Atlanta dispatch release and departure weather looks clear.» | Chưa kiểm chứng theo âm vị |
| 86 | `r50-5-voice-cut-snap.mp4` · `ba16fc2cf5f3` | Tương tự ca 85, ánh đỏ nền và cỡ mặt tăng rõ hơn cuối đoạn. | 0.85–6.13s «Flight deck. Pre-flight check is complete. First officer.…»<br>6.13–9.21s «Atlanta dispatch release and departure weather looks clear.» | Chưa kiểm chứng theo âm vị |
| 87 | `r50-6-voice-cut-dna.mp4` · `9ba8ff3cce0e` | Đưa mắt và đổi môi khi ngồi, giữ khung rộng hơn hai ca 85–86. | 0.24–3.04s «Flight deck pre-flight check is complete, first officer.»<br>4.18–8.50s «Fuel load matches our Atlanta dispatch release and…» | Chưa kiểm chứng theo âm vị |
| 88 | `r51-2-ots-cure.mp4` · `28e8ba5de45e` | Cận nghiêng người tóc vàng. Có nhiều mẫu môi hé giữa cảnh. | ASR không ra chữ | Chưa xác nhận có lời để chấm |
| 89 | `r51-3-dolly-unbounded.mp4` · `b8646bb011cf` | Từ toàn cảnh đi tới cận nghiêng. Đạo cụ cầm tay ra khỏi vùng dễ nhìn. | 1.94–7.86s «Boarding is right on schedule this morning. Everything…» | Chưa kiểm chứng theo âm vị |
| 90 | `r51-4-dolly-bounded.mp4` · `c24dc8bedca5` | Đi tới máy và dừng ở cỡ trung, vẫn tăng cỡ so với đầu. | 1.07–3.41s «Boarding is right on schedule this morning.»<br>5.33–8.81s «Everything on the walk-around looked sharp and ready…» | Chưa kiểm chứng theo âm vị |
| 91 | `r51-5-vert-1152x2048.mp4` · `c75d87ca1c73` | Khung dọc. Bên mặt sáng mạnh, hạ mắt và mỉm cười ở cuối. | 1.33–8.07s «Good morning from Gate B14 Mom. Our Boeing…» | Chưa kiểm chứng theo âm vị |
| 92 | `r51-6-vert-720x1280.mp4` · `84b9a8dc1a6c` | Khung dọc giữ ánh sáng dịu hơn. Cuối cúi nhìn ngoài khung. | 1.65–8.53s «Good morning from gate B14 mom our Boeing…» | Chưa kiểm chứng theo âm vị |


## 8. Tham khảo kỹ thuật từ InnoMuse 1.2.7 và mã nguồn đề xuất áp dụng cho `D:\Muse`

Mục này bổ sung **6 kỹ thuật lõi** được trích xuất tĩnh từ bộ cài InnoMuse 1.2.7 (`R01–R03`), đối chiếu với kiến trúc hiện tại của dự án cục bộ `D:\Muse` (`muse_studio`, `R04`) và biên soạn thành các module Python/JS đề xuất tương thích hợp đồng hiện hành (`R05`). Toàn bộ nội dung các mục 1–7 phía trên được giữ nguyên nguyên văn.

> **Nguyên tắc bảo toàn an toàn của `D:\Muse`**: Toàn bộ mã nguồn đề xuất ở mục 8 **không** thay thế hay làm suy yếu bất kỳ chốt chặn an toàn nào đã có trong `D:\Muse`, bao gồm `pre_submit_gate`, `CHALLENGE_PROBE_JS`, công tắc dừng toàn máy (`D:\Muse\muse_studio\core\send_halt.py`, `muse_halt.json`), khóa thuê tài khoản (`D:\Muse\muse_studio\core\lane_leases.py`, `lease_guard`) và sổ theo dõi chống gửi trùng (`unconfirmed_submissions.json`). Mục này tuyệt đối **không** chứa nội dung liên quan đến cấp phép/bản quyền hay vượt cơ chế bảo mật.

### 8.1. Nguồn tham khảo, phương pháp trích xuất và trạng thái kiểm chứng

| Mã | Nguồn / hiện vật tham chiếu | Thông số & bằng chứng trích xuất tĩnh |
| --- | --- | --- |
| R01 | Bộ cài gốc `InnoMuse-Setup-1.2.7.exe` (`c:\Users\ADMIN\Downloads\InnoMuse-Setup-1.2.7.exe\InnoMuse-Setup-1.2.7.exe`) | Kích thước **457.426.283 bytes**, SHA-256 `16e8f7f38ed5346545b49b08ac781de3e780f9dd6df35f7989e443c76e3c55d3`, đóng gói Inno Setup 6.7.0, `CompanyName: Innonet`, chưa ký Authenticode. Chỉ giải nén và đọc tĩnh, không thực thi bộ cài hay tệp nhị phân. |
| R02 | Kho mã nguồn/ứng dụng trích xuất tại `c:\Users\ADMIN\Downloads\InnoMuse-Setup-1.2.7.exe\extracted\app` | Trích xuất tĩnh **70/70** tệp ứng dụng phi-vendor khớp SHA-256 (0 sai lệch, manifest `extracted\installer_manifest.json`). Tệp tham chiếu chính: `candidate\app\worker\muse_page_script.js`, `install_device_guard.py`, `adapter\core.py`, `adapter\mcp_server.py`, `launch.py`, `enable_innomuse.py`, `studio.js`. |
| R03 | Gói Nuitka Onefile `NHDMuseAI-v1.1.exe` và thư viện `NHDMuseAI.dll` (`extracted\nuitka_unpacked`) | `NHDMuseAI-v1.1.exe` (**27.298.304 bytes**, SHA-256 `bfa6f0df7c6c37dfc565d2a2c64190401abde2e3c784fa3e8912d495862d258b`) giải nén tĩnh luồng Zstandard được **189/189** tệp khớp SHA-256 (manifest `extracted\nuitka_manifest.json`, 0 byte dư). `NHDMuseAI.dll` (**50.209.280 bytes**, SHA-256 `63527a550d4464a033bcf2ead877221b32b0c36a0c2251f28b8ce4dd75ba8ba4`) phân tích tĩnh qua khối hằng số Nuitka `stream_data` cho 55 module ứng dụng x64: `app.worker.{broker,muse_browser,muse_driver,muse_page,muse_runner,runner}` và `app.services.{chrome_cleanup,image_shrink,video_merge,video_upscale,upscale_service}`. |
| R04 | Mã nguồn dự án cục bộ `D:\Muse` (`muse_studio`) | Đối chiếu chỉ-đọc các tệp hiện hành: `D:\Muse\muse_studio\core\{account_manager.py,headless_muse_client.py,video_processor.py,send_halt.py,lane_leases.py}`, `D:\Muse\muse_studio\app.py`, `D:\Muse\CLAUDE.md`, `D:\Muse\AGENTS.md`. Không chỉnh sửa bất kỳ tệp nào trong `D:\Muse`. |
| R05 | Hồ sơ tổng hợp kỹ thuật phiên làm việc (`innomuse_to_muse_tech_report.md`) | Tổng hợp 6 nhóm kỹ thuật và bộ module viết lại cho `D:\Muse`; kiểm tra cú pháp tĩnh đạt **10/10** khối Python (`ast.parse`), **1/1** khối JS và **3/3** chuỗi JS nhúng (`node --check`). |

**ĐÃ CHỨNG MINH trong phạm vi trích xuất tĩnh**

- Đã giải nén và đối chiếu toàn vẹn **70/70** tệp ứng dụng văn bản (`R02`) và **189/189** tệp trong gói Nuitka Onefile (`R03`) từ bộ cài `R01`, tất cả khớp SHA-256 mà không thực thi `.exe`/`.dll`.
- Cơ chế gọi Next.js Server Action `fetchSubscriptionAction`, tầng RPC `window.__mss` (`sessions.list`, `chat.history`, `fs.raw`, `chat.cancel`), lớp bảo vệ API cục bộ (`install_device_guard.py`) và MCP stdio wrapper (`adapter\core.py`, `adapter\mcp_server.py`) được đọc trực tiếp từ mã nguồn JS/Python giải nén trong `R02`.
- Cấu trúc và tham số vận hành của `muse_browser`, `chrome_cleanup`, `image_shrink`, `video_merge`, `video_upscale`, `upscale_service` và `SendGate` được xác định từ khối hằng số tĩnh `stream_data` của `NHDMuseAI.dll` (`R03`).
- Hiện trạng các điểm nối tương ứng trong `D:\Muse` (`R04`) đã được đối chiếu trực tiếp qua đọc tệp, và bộ code đề xuất ở `8.3–8.8` đã kiểm tra cú pháp tĩnh đạt toàn bộ (`R05`).

**CHƯA KIỂM CHỨNG**

- Chưa triển khai hay chạy thực nghiệm các module đề xuất ở mục `8.3–8.9` trong `D:\Muse`, và chưa đối chứng runtime trực tiếp trên phiên `muse.ai` hiện tại (mức ổn định của `fetchSubscriptionAction`, giao thức `window.__mss`, hành vi Chromium `offscreen` hay hiệu năng upscale Real-ESRGAN Vulkan trên phần cứng cụ thể).
- Ghi chú công cụ phân tích: công cụ REA CLI (`rea-agents@6.10.1`) không khởi chạy được trên máy chủ do yêu cầu Node.js `^22.23.4 || ^24.22.1 || >=26.12.1` trong khi môi trường chạy Node `v24.19.0`; toàn bộ việc trích xuất và kiểm tra SHA-256 được thực hiện trực tiếp bằng script tĩnh Python/Node độc lập.

---

### 8.2. Tóm tắt điều hành & Ma trận ưu tiên áp dụng

#### Bối cảnh hiện tại trong `D:\Muse`
- `D:\Muse\muse_studio\core\account_manager.py` L890–L926 hiện đo hạn mức bằng cách nhấn `Ctrl+,` / click `[aria-label="Settings"]` mở modal UI rồi parse văn bản bằng regex (`parse_usage_from_settings_text`).
- `D:\Muse\muse_studio\core\headless_muse_client.py` L398–L458 phụ thuộc vào selector DOM (`[role="button"]`, nút `Download`, `page.expect_download`).
- `D:\Muse\muse_studio\core\video_processor.py` L81–L142 ghép video chưa thoát dấu nháy đơn `'` trong danh sách `concat`, chưa ghi file tạm atomic và chưa có fallback `-c copy` -> re-encode tự động; chưa hỗ trợ upscale 2K/4K ưu tiên thấp.
- `D:\Muse\muse_studio\app.py` L51–L57 đang mở `CORSMiddleware(allow_origins=["*"])` và chưa có lớp xác thực cục bộ trên `/api/*`.

#### Ma trận ưu tiên

| STT | Kỹ thuật từ InnoMuse | Tác động cho `D:\Muse` | Rủi ro tích hợp | Công sức | File mục tiêu tại `D:\Muse` | Tương thích Multi-Lane & Halt |
| --- | --- | --- | --- | --- | --- | --- |
| **1** | Đo Quota qua Next.js Server Action (`fetchSubscriptionAction`) | **Rất cao** (nhanh, không mở modal Settings, có `resetsAt` & `topup` chính xác) | Thấp (giữ nguyên fallback regex cũ) | Nhỏ | `muse_studio/core/muse_rpc_bridge.py`, `D:\Muse\muse_studio\core\account_manager.py` L910–L926 | Hoàn toàn tương thích |
| **2** | Cải tiến `VideoProcessor` (concat escape + atomic + upscale 2K/4K FFmpeg/Real-ESRGAN) | **Cao** (chống lỗi tên file có `'`, ghép tức thì, thêm upscale 2K/4K) | Rất thấp (module độc lập) | Nhỏ | `muse_studio/core/video_upscale_ai.py`, `D:\Muse\muse_studio\core\video_processor.py` L79–L143 | Hoàn toàn tương thích |
| **3** | Tầng RPC nội bộ `window.__mss` (`sessions.list`, `chat.history`, `fs.raw`, `chat.cancel`) | **Rất cao** (tải file kết quả & hủy session miễn nhiễm đổi DOM nút Download) | Trung bình (nên chạy chế độ fallback trước) | Trung bình | `muse_studio/core/muse_rpc_client.js`, `muse_studio/core/muse_rpc_bridge.py`, `D:\Muse\muse_studio\core\headless_muse_client.py` | Bảo toàn `pre_submit_gate` & `session_id` |
| **4** | Dọn Chrome mồ côi theo lease + `AsyncSendGate` (15–20s) | **Cao** (chống kẹt `user_data_dir` & giảm risk spam cùng 1 acc) | Trung bình (phải bắt buộc `lease_verified=True`) | Nhỏ | `muse_studio/core/chrome_orphan_guard.py`, `D:\Muse\muse_studio\core\headless_muse_client.py` | **Bắt buộc bỏ `sweep_profiles`**, chỉ kill đúng profile có lease |
| **5** | Nén ảnh tham chiếu trong RAM (`image_shrink`) + Bảo vệ API cục bộ & FastMCP | **Trung bình – Cao** (an toàn giới hạn 8 MB Muse + khóa CORS/API cục bộ + mở MCP cho agent) | Thấp | Trung bình | `muse_studio/core/image_shrink.py`, `D:\Muse\muse_studio\app.py`, `muse_studio/mcp_server.py` | Tôn trọng `send_halt` & `approve=True` |
| **6** | `VISIBLE_SHIM` + chế độ `offscreen` (qua `MUSE_BROWSER_MODE`) | **Dự phòng quan trọng** (dùng ngay nếu Muse siết headless) | Trung bình (đổi cờ mở Chromium) | Nhỏ | `muse_studio/core/browser_launch_profile.py`, `D:\Muse\muse_studio\core\headless_muse_client.py` L321–L332 | Mặc định giữ `headless`, chỉ bật khi cấu hình |

#### Sơ đồ tích hợp vào kiến trúc `D:\Muse`

```mermaid
flowchart LR
    AM["AccountManager (_extract_usage_info_sync)"] -- "1. Fast-path Server Action" --> QUOTA["muse_rpc_bridge.py (fetch_usage_via_action_*)"]
    AM -- "Fallback khi action doi" --> DOM_SET["Modal Settings Regex (cu)"]

    HMC["HeadlessMuseClient"] --> GATE["pre_submit_gate (CHALLENGE_PROBE_JS + send_halt + lease_guard)"]
    HMC --> GUARD["chrome_orphan_guard.py (lease_verified=True + AsyncSendGate 15-20s)"]
    HMC --> PROF["browser_launch_profile.py (MUSE_BROWSER_MODE + VISIBLE_SHIM)"]
    GATE -- "Chi goi sau gate PASS" --> RPC["MuseRpcBridge + muse_rpc_client.js (window.__mss)"]
    RPC -- "fs.raw / chat.history / cancel" --> BP["BatchPackager + unconfirmed_submissions.json"]

    VP["VideoProcessor.merge_project_videos_v2"] --> FFMPEG["FFmpeg (-c copy -> x264 fallback + atomic replace)"]
    UPSCALE["video_upscale_ai.py"] --> ESRGAN["FFmpeg 2K/4K hoac Real-ESRGAN Vulkan (low-priority)"]

    API["FastAPI app.py"] --> APIGUARD["LocalApiGuardMiddleware (same-origin + Bearer 0600)"]
    MCP["muse_studio/mcp_server.py (FastMCP stdio, approve=True)"] --> API
```

---

### 8.3. Kỹ thuật 1 — Đo Quota chính xác bằng Next.js Server Action (`fetchSubscriptionAction`) [Nguồn: R02, R04]

#### Vì sao nên áp dụng
Hiện tại `D:\Muse\muse_studio\core\account_manager.py` L890–L926 gọi `_open_settings_dialog_sync(page)` gửi phím `Ctrl+,`, chờ 1.8s–3s rồi dùng regex đọc văn bản hiển thị. Nếu UI tiếng khác hoặc bố cục modal đổi, regex dễ trả `None`.

InnoMuse (`extracted\app\candidate\app\worker\muse_page_script.js` L82–L107, nguồn R02) quét các file JS đã tải trong `performance.getEntriesByType('resource')` để tìm ID của Next.js Server Action `fetchSubscriptionAction` (ID dạng hex thay đổi theo từng lần build Muse), cache vào `window.__mssQuotaId`, rồi gửi thẳng `POST /` với header `Next-Action`. Kết quả trả về là JSON gốc của `subscription`, ánh xạ **1-1** sang đúng cấu trúc `usage_info` mà `AccountManager.get_effective_quota_pct()` đang đọc (`D:\Muse\muse_studio\core\account_manager.py` L761–L887).

#### Code áp dụng ngay: `muse_studio/core/muse_rpc_bridge.py` (Phần A — Quota Action)

```python
"""Muse.ai internal Next.js Server Action quota reader & schema mapper for D:\\Muse."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Dict, Optional

MUSE_QUOTA_JS = r"""
async () => {
  if (!window.__mssQuotaId) {
    const re = /createServerReference\)\("([0-9a-f]{20,})",[^;]{0,160}?"fetchSubscriptionAction"\)/;
    const urls = [...new Set(
      performance.getEntriesByType("resource")
        .map((e) => e.name)
        .filter((u) => /\.js(\?|$)/.test(u))
    )];
    for (const u of urls) {
      const src = await fetch(u).then((r) => (r.ok ? r.text() : "")).catch(() => "");
      const m = re.exec(src);
      if (m) {
        window.__mssQuotaId = m[1];
        break;
      }
    }
    if (!window.__mssQuotaId) return null;
  }
  const resp = await fetch("/", {
    method: "POST",
    credentials: "include",
    body: JSON.stringify([{}]),
    headers: {
      "Next-Action": window.__mssQuotaId,
      "Accept": "text/x-component",
      "Content-Type": "text/plain;charset=UTF-8",
    },
  });
  if (!resp.ok) {
    window.__mssQuotaId = "";
    return null;
  }
  const body = await resp.text();
  for (const line of body.split("\n")) {
    if (!line.includes('"success"')) continue;
    const colonIdx = line.indexOf(":");
    if (colonIdx < 0) continue;
    try {
      const parsed = JSON.parse(line.slice(colonIdx + 1));
      if (parsed && parsed.success && parsed.subscription) {
        return parsed.subscription;
      }
    } catch (_err) {
      // Skip non-JSON RSC flight lines.
    }
  }
  return null;
}
"""


def _finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _epoch_ms(raw: Any) -> Optional[int]:
    num = _finite_float(raw)
    if num is not None:
        return int(num * 1000) if num < 1e12 else int(num)
    if isinstance(raw, str) and raw.strip():
        try:
            iso = raw.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            return None
    return None


def subscription_to_usage_info(sub: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Map Muse fetchSubscriptionAction JSON to AccountManager usage_info schema."""
    if not isinstance(sub, dict) or not sub:
        return None

    usage = sub.get("usage") if isinstance(sub.get("usage"), dict) else {}
    raw_pct = usage.get("percentUsed")
    if raw_pct is None:
        raw_pct = sub.get("percentUsed")
    weekly_used = _finite_float(raw_pct)
    if weekly_used is not None:
        weekly_used = round(max(0.0, min(100.0, weekly_used)), 1)
        weekly_rem = round(max(0.0, 100.0 - weekly_used), 1)
    else:
        weekly_rem = None

    topup_total = _finite_float(usage.get("topupTotal") if "topupTotal" in usage else sub.get("topupTotal"))
    topup_balance = _finite_float(usage.get("topupBalance") if "topupBalance" in usage else sub.get("topupBalance"))
    bonus_rem_pct: Optional[float] = None
    bonus_used_pct: Optional[float] = None
    bonus_tokens_left: Optional[int] = int(round(topup_balance)) if topup_balance is not None else None
    if topup_total and topup_total > 0 and topup_balance is not None:
        ratio = max(0.0, min(1.0, topup_balance / topup_total))
        bonus_rem_pct = round(ratio * 100.0, 1)
        bonus_used_pct = round(100.0 - bonus_rem_pct, 1)
    elif bonus_tokens_left is not None and bonus_tokens_left > 0:
        bonus_rem_pct = 100.0
        bonus_used_pct = 0.0

    quota_status = str(usage.get("quotaStatus") or sub.get("quotaStatus") or "").strip()
    is_exhausted = bool(
        (weekly_used is not None and weekly_used >= 100.0 and not (bonus_tokens_left and bonus_tokens_left > 0))
        or (quota_status.upper() in {"EXHAUSTED", "EXCEEDED", "DEPLETED", "OUT"} and not (bonus_tokens_left and bonus_tokens_left > 0))
    )

    plan_name = str(sub.get("name") or ("Paid plan" if sub.get("isPaid") else "Free plan")).strip()
    resets_at_raw = usage.get("resetsAt") or sub.get("resetsAt")
    resets_at_ms = _epoch_ms(resets_at_raw)
    reset_text = str(usage.get("usageRowValueLabel") or sub.get("statusSubtitle") or "").strip() or None
    if not reset_text and resets_at_ms:
        dt = datetime.fromtimestamp(resets_at_ms / 1000.0, tz=timezone.utc).astimezone()
        reset_text = f"Resets at {dt.strftime('%Y-%m-%d %H:%M')}"

    rem_part = f"Còn {weekly_rem:g}% (đã dùng {weekly_used:g}%)" if weekly_used is not None else "Chưa rõ %"
    bonus_str = f" • Bonus: {bonus_tokens_left:,} tokens" if bonus_tokens_left is not None and bonus_tokens_left > 0 else ""
    reset_str = f" • {reset_text}" if reset_text else ""

    return {
        "plan": plan_name,
        "weekly_used_pct": weekly_used,
        "weekly_remaining_pct": weekly_rem,
        "reset_text": reset_text,
        "resets_at_ms": resets_at_ms,
        "quota_status": quota_status or None,
        "bonus_used_pct": bonus_used_pct,
        "bonus_remaining_pct": bonus_rem_pct,
        "bonus_tokens_left": bonus_tokens_left,
        "bonus_tokens_detail": f"{bonus_tokens_left:,} tokens" if bonus_tokens_left is not None else None,
        "is_exhausted": is_exhausted,
        "summary": f"{plan_name}: {rem_part}{bonus_str}{reset_str}",
        "checked_at": datetime.now().isoformat(),
        "source": "nextjs_server_action",
    }


def fetch_usage_via_action_sync(page: Any) -> Optional[Dict[str, Any]]:
    """Sync Playwright helper for AccountManager._extract_usage_info_sync."""
    try:
        sub = page.evaluate(MUSE_QUOTA_JS)
        return subscription_to_usage_info(sub) if isinstance(sub, dict) else None
    except Exception:
        return None


async def fetch_usage_via_action_async(page: Any) -> Optional[Dict[str, Any]]:
    """Async Playwright helper for HeadlessMuseClient."""
    try:
        sub = await page.evaluate(MUSE_QUOTA_JS)
        return subscription_to_usage_info(sub) if isinstance(sub, dict) else None
    except Exception:
        return None
```

#### Cách nối vào `D:\Muse\muse_studio\core\account_manager.py`
Tại hàm `_extract_usage_info_sync` (`D:\Muse\muse_studio\core\account_manager.py` L910–L926), chỉ cần chèn fast-path ở đầu hàm (giữ nguyên modal Settings làm fallback nếu action ID đổi cấu trúc):

```python
@staticmethod
def _extract_usage_info_sync(page) -> Optional[Dict[str, Any]]:
    """Ưu tiên đọc quota trực tiếp qua Next.js Server Action; fallback sang Settings dialog."""
    try:
        from .muse_rpc_bridge import fetch_usage_via_action_sync
    except ImportError:
        from core.muse_rpc_bridge import fetch_usage_via_action_sync

    fast = fetch_usage_via_action_sync(page)
    if fast is not None:
        return fast

    # Fallback: mở Settings dialog đọc text bằng regex như cũ
    try:
        dlg = AccountManager._open_settings_dialog_sync(page)
        if dlg.count() > 0 and dlg.is_visible():
            txt = dlg.inner_text(timeout=2500)
            page.keyboard.press("Escape")
            time.sleep(0.3)
            return AccountManager.parse_usage_from_settings_text(txt)
    except Exception:
        pass
    return None
```

---

### 8.4. Kỹ thuật 2 — Tầng RPC nội bộ `window.__mss` (`sessions.list`, `chat.history`, `fs.raw`, `chat.cancel`) [Nguồn: R02, R03, R04]

#### Vì sao nên áp dụng
Trong `D:\Muse\muse_studio\core\headless_muse_client.py` L417–L457, quá trình chờ và tải kết quả hiện phụ thuộc vào DOM:
1. Tìm thẻ `[role="button"]:has-text("...zip")` -> cuộn trang -> click vào thẻ -> chờ nút `Download` -> `page.expect_download()`.
2. Nếu React re-render chậm, thẻ nằm trong virtual list, hoặc giao diện đổi chữ/cấu trúc nút `Download`, Playwright dễ timeout dù file đã sinh xong trên Muse VM.

InnoMuse giải quyết bằng cách tiêm script `extracted\app\candidate\app\worker\muse_page_script.js`, nguồn R02 vào trang để gọi trực tiếp:
- `sessions.list` (trạng thái chạy/xong/hủy của từng `session_id`)
- `chat.history` (lấy toàn bộ danh sách file sinh ra kèm `display_text`, xử lý giới hạn 50 sự kiện bằng `thread_mark`/`events_after`)
- `fs.raw` (đọc byte file trực tiếp từ đường dẫn `sandbox://...` theo từng chunk base64, ghi atomic sang `.part` rồi `os.replace`)
- `chat.cancel` (hủy session ngay lập tức qua RPC)

#### Code áp dụng ngay — File JS: `muse_studio/core/muse_rpc_client.js`

```javascript
function pageMain(CHUNK) {
  const rt = () => window.__hatchEarlyGatewayRuntimeState.activeRuntime.getSnapshot();

  const findChatContext = () => {
    if (!document.body) return null;
    let root = null;
    for (const el of [document.body, ...document.querySelectorAll("body *")].slice(0, 80)) {
      const key = Object.keys(el).find(
        (k) => k.startsWith("__reactContainer") || k.startsWith("__reactFiber")
      );
      if (key) {
        root = el[key];
        break;
      }
    }
    if (!root) return null;
    if (root.stateNode && root.stateNode.current) root = root.stateNode.current;
    const stack = [root];
    for (let n = 0; stack.length && n < 300000; n += 1) {
      const f = stack.pop();
      const v = f && f.memoizedProps ? f.memoizedProps.value : null;
      if (v && typeof v.sendMessage === "function" && typeof v.ensureActiveChatSendReady === "function") {
        return v;
      }
      if (f && f.child) stack.push(f.child);
      if (f && f.sibling) stack.push(f.sibling);
    }
    return null;
  };

  const files = new Map();
  let fileSeq = 0;
  const toBase64 = (u8) => {
    let s = "";
    for (let i = 0; i < u8.length; i += 32768) {
      s += String.fromCharCode.apply(null, u8.subarray(i, i + 32768));
    }
    return btoa(s);
  };

  return (window.__mss = {
    async login() {
      try {
        const r = await fetch("/api/session", { credentials: "include" });
        const j = await r.json().catch(() => ({}));
        return {
          loggedIn: r.status === 200 && Boolean(findChatContext()),
          http: r.status,
          status: j.status || null,
          vm: j.vm_state || null,
        };
      } catch (_err) {
        return { loggedIn: false, http: 0, status: null, vm: null };
      }
    },

    async send(text, atts, thread = "") {
      let c = findChatContext();
      for (let k = 0; !c && k < 20; k += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        c = findChatContext();
      }
      if (!c) return { ok: false, reason: `not_ready (${location.pathname})` };
      const r = await c.sendMessage(
        text,
        atts,
        thread
          ? { targetRoute: { kind: "thread", sessionId: thread }, waitForReadiness: true }
          : { createNewThread: true, waitForReadiness: true }
      );
      return {
        ok: Boolean(r && r.ok),
        sessionId: (r && r.sessionId) || (r && r.ok ? thread : ""),
        reason: (r && (r.reason || r.error)) || "",
      };
    },

    async status(sid) {
      const res = await rt().sendRequest("sessions.list", {});
      const sessions = (res && res.sessions) || [];
      const hit = sessions.find((s) => s.session_id === sid);
      return hit ? hit.status || null : null;
    },

    async result(sid) {
      const h = await rt().sendRequest("chat.history", { session_id: sid, limit: 50 });
      return ((h && h.chat_events) || [])
        .filter((e) => e.role === "assistant")
        .map((e) => ({
          text: e.display_text || "",
          images: (e.payload && e.payload.data && e.payload.data.images) || [],
          videos: (e.payload && e.payload.data && e.payload.data.videos) || [],
        }));
    },

    async open(sandboxPath) {
      const cleanPath = String(sandboxPath || "").replace(/^sandbox:\/\//, "");
      const r = await rt().sendRequest("fs.raw", { path: cleanPath });
      const blob = r instanceof Blob ? r : r.data;
      const id = ++fileSeq;
      files.set(id, blob);
      return { id, size: blob.size };
    },

    async slice(id, index) {
      const blob = files.get(id);
      if (!blob) throw new Error("Unknown opened sandbox file handle: " + id);
      const buf = await blob.slice(index * CHUNK, (index + 1) * CHUNK).arrayBuffer();
      return toBase64(new Uint8Array(buf));
    },

    closeFile(id) {
      files.delete(id);
      return null;
    },

    async cancel(sid) {
      await rt().sendRequest("chat.cancel", { session_id: sid });
      return null;
    },
  });
}
```

#### Code áp dụng ngay — `MuseRpcBridge` (Phần B của `muse_studio/core/muse_rpc_bridge.py`)

```python
"""Async Playwright RPC bridge for Muse.ai (self-healing __mss injection & chunked fs.raw download)."""
import base64
from functools import lru_cache
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_PATH = Path(__file__).with_name("muse_rpc_client.js")
CHUNK_BYTES = 512 * 1024  # 512 KiB per base64 IPC slice


@lru_cache(maxsize=1)
def _page_script_source() -> str:
    return SCRIPT_PATH.read_text(encoding="utf-8")


def _call_wrapper_js(script_source: str, chunk_bytes: int) -> str:
    # Self-healing guard: if the SPA navigates/reloads and clears window.__mss, reinject before calling.
    return (
        "([name, args, ms]) => new Promise((resolve, reject) => {"
        " const timer = setTimeout(() => reject(new Error('muse.ai RPC timeout on ' + name + ' (' + (ms / 1000) + 's)')), ms);"
        f" const mss = window.__mss || ({script_source})({chunk_bytes});"
        " Promise.resolve().then(() => mss[name](...args)).then("
        "  (v) => { clearTimeout(timer); resolve(v); },"
        "  (e) => { clearTimeout(timer); reject(e); }"
        " );"
        "})"
    )


def parse_assistant_events(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Flatten assistant chat events into {files: [{path, mime, byte_len}], text}."""
    files: List[Dict[str, Any]] = []
    texts: List[str] = []
    seen_paths = set()
    for ev in events or []:
        txt = str(ev.get("text") or "").strip()
        if txt:
            texts.append(txt)
        for kind, default_mime in (("videos", "video/mp4"), ("images", "image/png")):
            for item in ev.get(kind) or []:
                if not isinstance(item, dict) or item.get("missing"):
                    continue
                p = str(item.get("path") or item.get("sandbox_path") or "").strip()
                if not p or p in seen_paths:
                    continue
                seen_paths.add(p)
                files.append({
                    "path": p,
                    "mime": str(item.get("mime") or default_mime),
                    "byte_len": int(item.get("byte_len") or 0),
                })
    return {"files": files, "text": "\n".join(texts)}


def thread_mark(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Snapshot existing assistant events & file paths BEFORE sending another message into an existing thread."""
    seen: List[str] = []
    for ev in events or []:
        for kind in ("videos", "images"):
            for item in ev.get(kind) or []:
                if isinstance(item, dict) and item.get("path"):
                    seen.append(str(item["path"]))
    return {"count": len(events or []), "paths": sorted(set(seen))}


def events_after(events: List[Dict[str, Any]], mark: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return only new assistant events after `mark`, even if chat.history hit its 50-event cap."""
    if not mark:
        return list(events or [])
    ev_list = list(events or [])
    prev_count = int(mark.get("count") or 0)
    if len(ev_list) > prev_count:
        return ev_list[prev_count:]
    seen_paths = set(mark.get("paths") or [])
    for idx, ev in enumerate(ev_list):
        ev_paths = {
            str(it.get("path"))
            for kind in ("videos", "images")
            for it in (ev.get(kind) or [])
            if isinstance(it, dict) and it.get("path")
        }
        if ev_paths - seen_paths:
            return ev_list[idx:]
    return []


class MuseRpcBridge:
    """Async Playwright bridge wrapping window.__mss RPCs.

    SAFETY INVARIANT: `send_via_fiber(...)` MUST ONLY be called immediately after
    `await pre_submit_gate(page, account_id, lease_guard, batch_id)` succeeds.
    """

    def __init__(self, page: Any, *, isolated_world_fallback: bool = False):
        self.page = page
        self._isolated_world_fallback = isolated_world_fallback
        self._wrapper = _call_wrapper_js(_page_script_source(), CHUNK_BYTES)

    async def call(self, name: str, *args: Any, timeout_ms: int = 30000) -> Any:
        # Standard Playwright evaluates in main world for plain JS properties on DOM/window;
        # if Patchright is used, pass isolated_context=False when supported.
        kwargs: Dict[str, Any] = {}
        if self._isolated_world_fallback:
            kwargs["isolated_context"] = False
        return await self.page.evaluate(self._wrapper, [name, list(args), int(timeout_ms)], **kwargs)

    async def login_state(self) -> Tuple[str, Dict[str, Any]]:
        """Returns ('yes'|'maybe'|'no', raw_info)."""
        try:
            info = await self.call("login", timeout_ms=15000)
        except Exception:
            return "maybe", {}
        if not isinstance(info, dict):
            return "maybe", {}
        if info.get("loggedIn"):
            return "yes", info
        if info.get("http") == 200:
            return "maybe", info
        return "no", info

    async def send_via_fiber(
        self,
        text: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        thread_id: str = "",
        timeout_ms: int = 180000,
    ) -> Dict[str, Any]:
        """Submit directly through React fiber sendMessage (caller must pass pre_submit_gate first)."""
        res = await self.call("send", text, attachments or [], thread_id, timeout_ms=timeout_ms)
        return res if isinstance(res, dict) else {"ok": False, "reason": "invalid_response"}

    async def session_status(self, sid: str) -> Optional[str]:
        val = await self.call("status", sid, timeout_ms=20000)
        return str(val) if val else None

    async def chat_history_assistant(self, sid: str) -> List[Dict[str, Any]]:
        res = await self.call("result", sid, timeout_ms=30000)
        return res if isinstance(res, list) else []

    async def cancel_session(self, sid: str) -> None:
        await self.call("cancel", sid, timeout_ms=15000)

    async def download_sandbox_file(self, sandbox_path: str, dest_path: Path, max_bytes: int = 512 * 1024 * 1024) -> Path:
        """Stream a file from Muse sandbox:// via fs.raw chunks and write atomically."""
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        opened = await self.call("open", sandbox_path, timeout_ms=60000)
        file_id = int(opened["id"])
        total_size = int(opened["size"])
        if total_size <= 0 or total_size > max_bytes:
            raise ValueError(f"Unexpected sandbox file size {total_size} for {sandbox_path}")

        parts = (total_size + CHUNK_BYTES - 1) // CHUNK_BYTES
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dest_path.name}.", suffix=".part", dir=dest_path.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                for idx in range(parts):
                    b64_chunk = await self.call("slice", file_id, idx, timeout_ms=60000)
                    out.write(base64.b64decode(b64_chunk))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp_name, dest_path)
            return dest_path
        except Exception:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise
        finally:
            try:
                await self.call("closeFile", file_id, timeout_ms=10000)
            except Exception:
                pass
```

#### Tích hợp vào `HeadlessMuseClient` (`D:\Muse\muse_studio\core\headless_muse_client.py` L430–L461)
- Khi bước tìm nút `Download` theo DOM thất bại (`if await dl_btn.count() == 0:`), thay vì ném lỗi ngay và làm kẹt batch sang `UNCONFIRMED`, tạo `rpc = MuseRpcBridge(page)`, trích `session_id` từ URL `/thread/<sid>` của tab hiện tại, gọi `parse_assistant_events(await rpc.chat_history_assistant(sid))` tìm file `.zip` khớp `expected_zip_name`, rồi tải trực tiếp qua `await rpc.download_sandbox_file(sandbox_path, expected_result_zip)`.
- Lưu lại `session_id` ngay vào sổ gửi (send ledger) để nếu mất điện/timeout vẫn có thể đối soát `chat.history` hoặc `cancel_session(sid)`.

---

### 8.5. Kỹ thuật 3 — `VISIBLE_SHIM` + Chế độ `offscreen` chống throttle (tùy chọn bật qua env `MUSE_BROWSER_MODE`) [Nguồn: R03, R04]

#### Vì sao nên áp dụng
- Theo `NHDMuseAI.dll :: app.worker.muse_browser` — nguồn R03 (trích xuất từ metadata Nuitka), InnoMuse không bao giờ chạy `headless=True` vì Next.js + React hydration có thể bị trình duyệt throttle hoặc nhận diện headless. Thay vào đó nó chạy `headless=False`, đẩy cửa sổ ra ngoài màn hình (`--window-position=-2400,-2400`, `--window-size=1280,860`), tắt tính năng occlusion của Windows (`--disable-features=CalculateNativeWinOcclusion`) và tiêm `VISIBLE_SHIM` để `document.hidden === false` và `requestAnimationFrame` luôn chạy đều.
- **Lưu ý chuyển đổi an toàn cho `D:\Muse`**: Mặc định giữ nguyên `MUSE_BROWSER_MODE=headless` để không làm đổi hành vi các test và chạy nền hiện có; chỉ chuyển sang `MUSE_BROWSER_MODE=offscreen` khi cần né phát hiện headless. Nếu bạn nâng từ `playwright` lên `patchright`, nhớ truyền `isolated_context=False` vào `page.evaluate(...)` (bởi Patchright mặc định chạy `evaluate` trong isolated world nên không thấy `window.__hatchEarlyGatewayRuntimeState`).

#### Code áp dụng ngay: `muse_studio/core/browser_launch_profile.py`

```python
"""Browser launch profiles ('headless' default vs 'offscreen' anti-throttle mode) for D:\\Muse."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

VISIBLE_SHIM_JS = r"""
(() => {
  try {
    Object.defineProperty(Document.prototype, "visibilityState", {
      get: () => "visible",
      configurable: true,
    });
    Object.defineProperty(Document.prototype, "hidden", {
      get: () => false,
      configurable: true,
    });
  } catch (_err) {
    // Ignore if already non-configurable.
  }
  const origRaf = window.requestAnimationFrame.bind(window);
  const origCaf = window.cancelAnimationFrame.bind(window);
  const timers = new Map();
  let seq = 0;
  window.requestAnimationFrame = (cb) => {
    const id = ++seq;
    let done = false;
    const fire = (ts) => {
      if (done) return;
      done = true;
      timers.delete(id);
      cb(ts);
    };
    timers.set(id, [origRaf(fire), setTimeout(() => fire(performance.now()), 16)]);
    return id;
  };
  window.cancelAnimationFrame = (id) => {
    const pair = timers.get(id);
    if (pair) {
      origCaf(pair[0]);
      clearTimeout(pair[1]);
      timers.delete(id);
    }
  };
})();
"""

DEFAULT_WINDOW_SIZE = "1280,860"
OFFSCREEN_POSITION = "-2400,-2400"


def resolve_browser_mode(mode: Optional[str] = None) -> str:
    raw = (mode or os.environ.get("MUSE_BROWSER_MODE") or "headless").strip().lower()
    return "offscreen" if raw == "offscreen" else "headless"


def build_launch_args(
    profile_dir: Path,
    proxy_cfg: Optional[Dict[str, Any]] = None,
    mode: Optional[str] = None,
    accept_downloads: bool = True,
) -> Dict[str, Any]:
    """Build launch_persistent_context kwargs compatible with HeadlessMuseClient & MuseBrowserWorker."""
    selected = resolve_browser_mode(mode)
    args: List[str] = [
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
    ]
    if selected == "offscreen":
        args.extend([
            "--hide-crash-restore-bubble",
            f"--window-size={DEFAULT_WINDOW_SIZE}",
            f"--window-position={OFFSCREEN_POSITION}",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-features=CalculateNativeWinOcclusion",
        ])

    launch_kwargs: Dict[str, Any] = {
        "user_data_dir": str(Path(profile_dir)),
        "headless": selected != "offscreen",
        "accept_downloads": accept_downloads,
        "args": args,
    }
    if selected == "offscreen":
        launch_kwargs["no_viewport"] = True
    if proxy_cfg:
        launch_kwargs["proxy"] = proxy_cfg
    return launch_kwargs


async def apply_offscreen_shim_async(context: Any, mode: Optional[str] = None) -> None:
    """Attach VISIBLE_SHIM_JS to BrowserContext when running in 'offscreen' mode."""
    if resolve_browser_mode(mode) == "offscreen":
        await context.add_init_script(VISIBLE_SHIM_JS)
```

---

### 8.6. Kỹ thuật 4 — Dọn Chrome mồ côi an toàn đa-lane (`chrome_orphan_guard.py`) + `AsyncSendGate` giãn cách 15–20s [Nguồn: R03, R04]

#### Cảnh báo an toàn cực kỳ quan trọng cho `D:\Muse`
- Trong InnoMuse (`chrome_cleanup.py`, nguồn R03: `NHDMuseAI.dll :: app.services.chrome_cleanup`), ứng dụng gọi `sweep_profiles(profiles_dir)` lúc khởi động để giết **tất cả** `chrome.exe` dùng bất kỳ profile nào trong `profiles/`.
- **Tuyệt đối KHÔNG dùng `sweep_profiles` trong `D:\Muse`!** Bởi `D:\Muse` chạy **đa lane đồng thời** (`D:\Muse\CLAUDE.md`, `D:\Muse\AGENTS.md`): nhiều session có thể đang giữ lease các tài khoản khác nhau cùng lúc. Việc quét cả thư mục `profiles/` sẽ giết nhầm Chrome của lane khác đang render.
- **Giải pháp đúng cho `D:\Muse`**: Chỉ dọn **đúng 1 thư mục `profile_dir` duy nhất** và **bắt buộc cờ `lease_verified=True`** sau khi tiến trình hiện tại đã giữ khóa profile/lease hợp lệ. Đồng thời bổ sung `AsyncSendGate` (lấy ý tưởng từ `SendGate` trong `app.worker.broker` của InnoMuse [R03]) để đảm bảo các thao tác gửi liên tiếp trên cùng 1 tài khoản luôn cách nhau 15–20 giây ngẫu nhiên.

#### Code áp dụng ngay: `muse_studio/core/chrome_orphan_guard.py`

```python
"""Lease-safe orphan Chrome cleanup (single profile only) and per-account AsyncSendGate for D:\\Muse."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import random
import re
import subprocess
import time
from typing import Callable, Dict, List, Optional, Tuple

try:
    from .config import PROFILES_DIR
except ImportError:
    from core.config import PROFILES_DIR

_UDD_RE = re.compile(r'--user-data-dir=(?:"([^"]+)"|(\S+))', re.IGNORECASE)


def _norm_path(raw: str) -> str:
    return os.path.normcase(str(Path(raw.strip()).resolve()))


def extract_user_data_dir(cmdline: str) -> Optional[str]:
    match = _UDD_RE.search(cmdline or "")
    if not match:
        return None
    return match.group(1) or match.group(2)


def list_chrome_processes_windows() -> List[Tuple[int, str]]:
    if os.name != "nt":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" | "
        "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0:
        return []
    out: List[Tuple[int, str]] = []
    for line in res.stdout.splitlines():
        pid_s, sep, cmdline = line.partition("\t")
        if sep and pid_s.strip().isdigit():
            out.append((int(pid_s.strip()), cmdline))
    return out


def kill_orphan_profile_chrome(
    profile_dir: Path,
    *,
    profiles_root: Path = PROFILES_DIR,
    lease_verified: bool = False,
) -> int:
    """Kill ONLY chrome.exe processes whose --user-data-dir matches `profile_dir`.

    Safety invariants:
    - Refuses unless `lease_verified=True` (prevents killing Chrome owned by another lane).
    - Requires `profile_dir` to be strictly inside `profiles_root` (never touches user's personal Chrome
      and never sweeps the whole `profiles_root`).
    """
    if not lease_verified:
        raise PermissionError("Refusing to clean Chrome profile without verified lane/profile lease.")
    root_res = Path(profiles_root).resolve()
    target_res = Path(profile_dir).resolve()
    if target_res == root_res or not target_res.is_relative_to(root_res):
        raise ValueError(f"Profile dir {target_res} is outside profiles_root {root_res}")

    target_norm = _norm_path(str(target_res))
    killed = 0
    for pid, cmdline in list_chrome_processes_windows():
        udd = extract_user_data_dir(cmdline)
        if not udd:
            continue
        try:
            if _norm_path(udd) != target_norm:
                continue
        except OSError:
            continue
        res = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            killed += 1
    return killed


class AsyncSendGate:
    """Per-account async pacing gate enforcing randomized 15-20s gaps between submit starts.

    If a task is cancelled or fails BEFORE calling `mark_started()`, `release()` frees the slot
    without advancing the cooldown timer.
    """

    def __init__(
        self,
        gap_range: Tuple[float, float] = (15.0, 20.0),
        clock: Callable[[], float] = time.monotonic,
        rand_fn: Callable[[float, float], float] = random.uniform,
    ):
        self._gap_low, self._gap_high = float(gap_range[0]), float(gap_range[1])
        self._clock = clock
        self._rand = rand_fn
        self._locks: Dict[str, asyncio.Lock] = {}
        self._next_at: Dict[str, float] = {}
        self._held: Dict[str, asyncio.Task[Any]] = {}

    def _lock_for(self, account_id: str) -> asyncio.Lock:
        lock = self._locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[account_id] = lock
        return lock

    async def acquire_turn(self, account_id: str) -> None:
        lock = self._lock_for(account_id)
        await lock.acquire()
        self._held[account_id] = asyncio.current_task()  # type: ignore[assignment]
        try:
            while True:
                remaining = self._next_at.get(account_id, 0.0) - self._clock()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(remaining, 1.0))
        except BaseException:
            self.release(account_id)
            raise

    def mark_started(self, account_id: str) -> None:
        """Schedule the next gap right as the real submit begins, then release the turn."""
        self._next_at[account_id] = self._clock() + self._rand(self._gap_low, self._gap_high)
        self.release(account_id)

    def release(self, account_id: str) -> None:
        task = asyncio.current_task()
        if self._held.get(account_id) is task:
            self._held.pop(account_id, None)
            lock = self._locks.get(account_id)
            if lock and lock.locked():
                lock.release()
```

---

### 8.7. Kỹ thuật 5 — Nén ảnh trong RAM + Củng cố `VideoProcessor` + Upscale 2K/4K (`FFmpeg` & `Real-ESRGAN Vulkan`) [Nguồn: R03, R04]

#### 8.7.1. Nén ảnh tham chiếu trong RAM chỉ khi vượt ngân sách (`muse_studio/core/image_shrink.py`) [Nguồn: R03 :: `app.services.image_shrink`]
Khác với `normalize_first_frame` (chuẩn hóa kích thước frame đầu `1280×720`/`720×1280`), bộ đính kèm nhiều ảnh tham chiếu có thể vượt giới hạn tổng `8 MB` của Muse. Hàm dưới đây giữ nguyên byte gốc nếu tổng `<= 8 MB`, và chỉ nén vừa đủ trong RAM khi vượt giới hạn:

```python
"""In-memory attachment shrinking when total reference payload exceeds Muse's 8 MiB limit."""
from __future__ import annotations

import io
from typing import Iterable, List, Tuple

from PIL import Image, ImageOps

MAX_TOTAL_BYTES = 8 * 1024 * 1024
SAFETY_FACTOR = 0.92
START_EDGE = 2048
STEP = 0.85
SOFT_MIN_EDGE = 512
HARD_MIN_EDGE = 320
QUALITIES = (90, 82, 74, 65)


def _flatten_alpha(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return image.convert("RGB") if image.mode != "RGB" else image


def _encode_within_budget(raw: bytes, budget: int) -> Tuple[str, bytes]:
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        work = ImageOps.exif_transpose(im)
        has_alpha = work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info)
        edges: List[int] = []
        edge = min(max(work.size), START_EDGE)
        while edge >= SOFT_MIN_EDGE:
            edges.append(int(edge))
            edge = int(edge * STEP)
        if HARD_MIN_EDGE not in edges:
            edges.append(HARD_MIN_EDGE)

        for max_edge in edges:
            w, h = work.size
            if max(w, h) > max_edge:
                scale = max_edge / max(w, h)
                resized = work.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
            else:
                resized = work
            if has_alpha:
                buf = io.BytesIO()
                resized.save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
                if len(data) <= budget:
                    return "image/png", data
            flat = _flatten_alpha(resized)
            for q in QUALITIES:
                buf = io.BytesIO()
                flat.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
                data = buf.getvalue()
                if len(data) <= budget:
                    return "image/jpeg", data

    raise ValueError("Ảnh gửi kèm quá 8MB (giới hạn của Muse). Bớt ảnh hoặc dùng ảnh nhỏ hơn.")


def fit_attachments_in_memory(
    items: Iterable[Tuple[str, bytes]],
    max_total_bytes: int = MAX_TOTAL_BYTES,
) -> List[Tuple[str, bytes]]:
    """Keep originals byte-for-byte when total <= max_total_bytes; shrink only oversized items."""
    raw_list = list(items)
    if not raw_list:
        return []
    total = sum(len(data) for _, data in raw_list)
    if total <= max_total_bytes:
        return raw_list

    per_item_budget = max(32 * 1024, int((max_total_bytes * SAFETY_FACTOR) / len(raw_list)))
    out: List[Tuple[str, bytes]] = []
    for mime, data in raw_list:
        if len(data) <= per_item_budget:
            out.append((mime, data))
        else:
            out.append(_encode_within_budget(data, per_item_budget))
    if sum(len(d) for _, d in out) > max_total_bytes:
        raise ValueError("Tổng dung lượng ảnh tham chiếu vẫn vượt 8MB sau khi nén.")
    return out
```

#### 8.7.2. Nâng cấp `VideoProcessor.merge_project_videos` (sửa 3 lỗi ở `D:\Muse\muse_studio\core\video_processor.py` L79–L143) [Nguồn: R03 :: `app.services.video_merge`, R04]
Hàm hiện tại trong `D:\Muse`: (1) nối chuỗi `file '{clean_path}'` sẽ vỡ nếu tên thư mục chứa dấu nháy đơn `'`, (2) ghi thẳng vào `output_path` dễ hỏng file cũ nếu lỗi giữa chừng, (3) không tự chuyển từ `-c copy` sang re-encode khi lệch stream. Bản nâng cấp:

```python
"""Drop-in hardened merge_project_videos_v2 for D:\\Muse\\muse_studio\\core\\video_processor.py."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import Any, Dict, List


def _concat_quote(path: Path) -> str:
    # FFmpeg concat demuxer requires forward slashes and '\'' for single quotes.
    norm = str(path.resolve()).replace("\\", "/")
    return "'" + norm.replace("'", "'\\''") + "'"


def merge_project_videos_v2(
    clips_list: List[Path],
    output_path: Path,
    *,
    ffmpeg_bin: str = "ffmpeg",
    prefer_stream_copy: bool = True,
) -> Dict[str, Any]:
    """Concatenate clips atomically: try fast `-c copy` first, fallback to libx264 re-encode."""
    valid_clips = [Path(p) for p in clips_list if Path(p).is_file() and Path(p).stat().st_size > 0]
    if len(valid_clips) < 2:
        return {"success": False, "error": "Cần ít nhất 2 video hợp lệ để ghép"}

    output_path = Path(output_path).resolve()
    if any(c.resolve() == output_path for c in valid_clips):
        return {"success": False, "error": "File đích không được trùng với video nguồn"}

    output_path.parent.mkdir(parents=True, exist_ok=True)
    concat_txt = output_path.with_name(f".{output_path.stem}.concat.txt")
    tmp_out = output_path.with_name(f".{output_path.stem}.tmp{output_path.suffix or '.mp4'}")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        concat_txt.write_text("\n".join(f"file {_concat_quote(c)}" for c in valid_clips), encoding="utf-8")
        commands = []
        if prefer_stream_copy:
            commands.append(([
                ffmpeg_bin, "-y", "-f", "concat", "-safe", "0",
                "-i", str(concat_txt), "-c", "copy", "-movflags", "+faststart", str(tmp_out),
            ], "stream_copy"))
        commands.append(([
            ffmpeg_bin, "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_txt), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-preset", "veryfast", "-crf", "19", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(tmp_out),
        ], "reencode_x264"))

        last_err = ""
        used_mode = ""
        for cmd, mode in commands:
            tmp_out.unlink(missing_ok=True)
            proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags)
            if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
                os.replace(tmp_out, output_path)
                used_mode = mode
                break
            last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[-1200:]
        else:
            return {"success": False, "error": last_err or "FFmpeg merge thất bại"}

        return {
            "success": True,
            "mode": used_mode,
            "output_path": str(output_path),
            "clips_count": len(valid_clips),
            "size_bytes": output_path.stat().st_size,
        }
    finally:
        concat_txt.unlink(missing_ok=True)
        tmp_out.unlink(missing_ok=True)
```

#### 8.7.3. Pipeline Upscale 2K/4K ưu tiên thấp (`muse_studio/core/video_upscale_ai.py`) [Nguồn: R03 :: `app.services.{video_upscale,upscale_service}`]
Tham khảo trực tiếp từ `NHDMuseAI.dll :: app.services.video_upscale` & `upscale_service` của InnoMuse [R03]: hỗ trợ cả `ffmpeg` (Lanczos + Unsharp CRF 16) và `ai` (`realesrgan-ncnn-vulkan.exe` kèm dọn thư mục tạm), chạy ở ưu tiên tiến trình thấp để không làm đơ máy đang render/làm việc.

```python
"""Low-priority 2K/4K video upscaler (FFmpeg Lanczos or Real-ESRGAN Vulkan) for D:\\Muse."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Callable, Optional

WIDTHS = {"2K": 2560, "4K": 3840}


def low_priority_flags() -> int:
    if os.name != "nt":
        return 0
    return getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000) | getattr(subprocess, "CREATE_NO_WINDOW", 0)


def half_threads() -> int:
    return max(1, (os.cpu_count() or 2) // 2)


def non_overwriting_output_path(source: Path, output_dir: Path, target: str = "2K") -> Path:
    label = "4K" if str(target).upper() == "4K" else "2K"
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = source.stem
    suffix = source.suffix or ".mp4"
    candidate = output_dir / f"{stem}_{label}{suffix}"
    counter = 2
    while candidate.exists() or os.path.normcase(str(candidate.resolve())) == os.path.normcase(str(source.resolve())):
        candidate = output_dir / f"{stem}_{label}_{counter}{suffix}"
        counter += 1
    return candidate


def _probe_fps(ffprobe_bin: str, source: Path) -> str:
    res = subprocess.run(
        [
            ffprobe_bin, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=r_frame_rate",
            "-of", "default=nokey=1:noprint_wrappers=1", str(source),
        ],
        capture_output=True,
        text=True,
        creationflags=low_priority_flags(),
    )
    raw = (res.stdout or "").strip()
    if "/" in raw:
        num_s, _, den_s = raw.partition("/")
        try:
            val = float(num_s) / float(den_s)
            if val > 0:
                return f"{val:.3f}"
        except (ValueError, ZeroDivisionError):
            pass
    return "24"


def upscale_video_ffmpeg(
    source: Path,
    output_dir: Path,
    *,
    target: str = "2K",
    sharpen: bool = True,
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    label = "4K" if str(target).upper() == "4K" else "2K"
    width = WIDTHS[label]
    dest = non_overwriting_output_path(Path(source), Path(output_dir), label)
    tmp_dest = dest.with_name(f".{dest.name}.tmp{dest.suffix}")
    vf = f"scale={width}:-2:flags=lanczos" + (",unsharp=5:5:0.6:3:3:0.0" if sharpen else "")
    cmd = [
        ffmpeg_bin, "-y", "-i", str(source),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "slow", "-crf", "16",
        "-threads", str(half_threads()),
        "-c:a", "copy", "-movflags", "+faststart", str(tmp_dest),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=low_priority_flags())
        if proc.returncode != 0 or not tmp_dest.is_file():
            raise RuntimeError((proc.stderr or "FFmpeg upscale failed")[-1000:])
        os.replace(tmp_dest, dest)
        return dest
    finally:
        tmp_dest.unlink(missing_ok=True)


def upscale_video_realesrgan(
    source: Path,
    output_dir: Path,
    realesrgan_exe: Path,
    *,
    target: str = "4K",
    model: str = "realesr-animevideov3-x2",
    scale: int = 2,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """Extract PNG frames -> realesrgan-ncnn-vulkan -> reassemble keeping source audio."""
    source = Path(source)
    realesrgan_exe = Path(realesrgan_exe)
    if not realesrgan_exe.is_file():
        raise FileNotFoundError(f"Missing realesrgan binary: {realesrgan_exe}")

    label = "4K" if str(target).upper() == "4K" else "2K"
    width = WIDTHS[label]
    dest = non_overwriting_output_path(source, Path(output_dir), label)
    tmp_dest = dest.with_name(f".{dest.name}.tmp{dest.suffix}")
    fps = _probe_fps(ffprobe_bin, source)
    workdir = Path(tempfile.mkdtemp(prefix="muse_upscale_"))
    frames_in = workdir / "in"
    frames_out = workdir / "out"
    frames_in.mkdir()
    frames_out.mkdir()

    try:
        p1 = subprocess.run(
            [ffmpeg_bin, "-y", "-i", str(source), str(frames_in / "frame_%08d.png")],
            capture_output=True,
            text=True,
            creationflags=low_priority_flags(),
        )
        if p1.returncode != 0:
            raise RuntimeError((p1.stderr or "Frame extraction failed")[-1000:])

        total_frames = sum(1 for f in frames_in.iterdir() if f.suffix == ".png")
        if total_frames == 0:
            raise RuntimeError("No frames extracted from video")

        proc = subprocess.Popen(
            [
                str(realesrgan_exe),
                "-i", str(frames_in),
                "-o", str(frames_out),
                "-n", model,
                "-s", str(scale),
                "-f", "png",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=low_priority_flags(),
        )
        while proc.poll() is None:
            if on_progress:
                done = sum(1 for f in frames_out.iterdir() if f.suffix == ".png")
                on_progress(done, total_frames)
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        if proc.returncode != 0:
            err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "ignore")
            raise RuntimeError(f"Real-ESRGAN failed ({proc.returncode}): {err[-800:]}")

        p3 = subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-framerate", fps,
                "-i", str(frames_out / "frame_%08d.png"),
                "-i", str(source),
                "-map", "0:v:0", "-map", "1:a:0?",
                "-vf", f"scale={width}:-2:flags=lanczos",
                "-c:v", "libx264", "-preset", "slow", "-crf", "16",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart", str(tmp_dest),
            ],
            capture_output=True,
            text=True,
            creationflags=low_priority_flags(),
        )
        if p3.returncode != 0 or not tmp_dest.is_file():
            raise RuntimeError((p3.stderr or "Reassemble failed")[-1000:])
        os.replace(tmp_dest, dest)
        return dest
    finally:
        tmp_dest.unlink(missing_ok=True)
        shutil.rmtree(workdir, ignore_errors=True)
```

---

### 8.8. Kỹ thuật 6 — Gia cố bảo mật Local FastAPI (`D:\Muse\muse_studio\app.py`) & Local FastMCP Server (`muse_studio/mcp_server.py`) [Nguồn: R02, R04]

#### Vấn đề hiện tại trong `D:\Muse\muse_studio\app.py`
Tại `D:\Muse\muse_studio\app.py` L51–L57, `CORSMiddleware(allow_origins=["*"])` kết hợp không có token xác thực cho `/api/*` đồng nghĩa một trang web độc hại bất kỳ mở trên trình duyệt có thể gọi `fetch("http://127.0.0.1:8000/api/accounts")` hoặc kích hoạt `/api/render/start` (CSRF/DNS-rebinding local).

#### 8.8.1. `LocalApiGuardMiddleware` (áp dụng mẫu từ `R02: extracted\app\install_device_guard.py`)
Cho phép Web UI chạy trên chính `127.0.0.1:8000` / `localhost:8000` hoạt động bình thường qua same-origin, nhưng chặn mọi `Origin` lạ và buộc mọi script/CLI/MCP ngoài trình duyệt phải gửi `Authorization: Bearer <token>` đọc từ file quyền hạn chế `0600`.

```python
"""Drop-in FastAPI local API guard middleware & token provisioning for D:\\Muse\\muse_studio\\app.py."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
from typing import Iterable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

ALLOWED_ORIGINS = frozenset({"http://127.0.0.1:8000", "http://localhost:8000"})
ALLOWED_HOSTS = frozenset({"127.0.0.1:8000", "localhost:8000"})


def ensure_local_api_token(token_file: Path) -> str:
    token_file = Path(token_file)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if not token_file.exists():
        fd = os.open(token_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secrets.token_urlsafe(32))
    return token_file.read_text(encoding="utf-8").strip()


class LocalApiGuardMiddleware(BaseHTTPMiddleware):
    """Require same-origin Web UI OR valid Bearer token on /api/* routes."""

    def __init__(self, app, *, token_file: Path, allowed_origins: Iterable[str] = ALLOWED_ORIGINS):
        super().__init__(app)
        self.token_file = Path(token_file)
        self.allowed_origins = frozenset(allowed_origins)
        self._token = ensure_local_api_token(self.token_file)

    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith("/api/"):
            return await call_next(request)

        auth = request.headers.get("authorization", "")
        if auth:
            if not secrets.compare_digest(auth, f"Bearer {self._token}"):
                return JSONResponse({"detail": "Invalid local API token"}, status_code=401)
            return await call_next(request)

        origin = request.headers.get("origin")
        if origin in self.allowed_origins:
            return await call_next(request)

        sec_fetch = request.headers.get("sec-fetch-site")
        host = request.headers.get("host", "")
        if sec_fetch == "same-origin" and host in ALLOWED_HOSTS:
            return await call_next(request)

        return JSONResponse({"detail": "Local API authentication required"}, status_code=401)
```

*Cách gắn vào `app.py`*: Thay `allow_origins=["*"]` bằng `allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"]` và thêm `app.add_middleware(LocalApiGuardMiddleware, token_file=DATA_DIR / "local-api-token.txt")`.

#### 8.8.2. Local FastMCP Server cho `D:\Muse` (`muse_studio/mcp_server.py`) [Nguồn: R02 :: `adapter\core.py`, `adapter\mcp_server.py`]
Tham khảo trực tiếp mẫu từ `extracted\app\adapter\core.py` + `extracted\app\adapter\mcp_server.py` của InnoMuse [R02]: bọc FastAPI `127.0.0.1:8000` thành MCP `stdio` server an toàn, luôn ẩn trường nhạy cảm (`redact`), chặn redirect (`_NoRedirect`), và bắt buộc `approve: bool = False` ở mọi công cụ gây tốn credit/thay đổi dữ liệu.

```python
"""Local-only FastMCP stdio server for D:\\Muse (requires explicit approve=True on mutations)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:
    raise SystemExit("Install official MCP SDK first: pip install mcp") from exc

BASE_URL = os.environ.get("MUSE_STUDIO_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN_FILE = Path(os.environ.get("MUSE_LOCAL_TOKEN_FILE", str(Path(__file__).resolve().parent / "data" / "local-api-token.txt")))
SENSITIVE_RE = re.compile(r"token|cookie|password|secret|authorization|raw_cookie", re.I)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = build_opener(_NoRedirect)
mcp = FastMCP(
    "MuseStudio",
    instructions="Local-only Muse Studio tools. Mutations and rendering require approve=true.",
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if SENSITIVE_RE.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(x) for x in value]
    return value


def _call_api(method: str, path: str, body: Optional[Dict[str, Any]] = None, *, effect: bool = False, approve: bool = False, timeout: float = 20.0) -> Any:
    if effect and approve is not True:
        raise ValueError("Operation has side effects and requires approve=True")
    if not BASE_URL.startswith(("http://127.0.0.1:", "http://localhost:")):
        raise ValueError("Refusing non-local Muse Studio endpoint")
    token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.is_file() else ""
    headers: Dict[str, str] = {"Accept": "application/json", "Origin": BASE_URL}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    raw_body: Optional[bytes] = None
    if body is not None:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(f"{BASE_URL}{path}", data=raw_body, method=method, headers=headers)
    try:
        with _OPENER.open(req, timeout=float(timeout)) as resp:
            data = resp.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                raise ValueError("Response exceeds 4 MiB")
            return redact(json.loads(data.decode("utf-8")))
    except HTTPError as err:
        detail = err.read(4096).decode("utf-8", "ignore")
        raise ValueError(f"HTTP {err.code}: {detail}") from None
    except (URLError, TimeoutError) as err:
        raise ValueError(f"Request failed: {err}") from None


@mcp.tool()
def accounts_list() -> Any:
    """List Muse accounts and active lane leases (cookies/tokens redacted)."""
    return _call_api("GET", "/api/accounts")


@mcp.tool()
def projects_list() -> Any:
    """List Muse Studio projects."""
    return _call_api("GET", "/api/projects")


@mcp.tool()
def project_get(project_id: str) -> Any:
    """Get full detail for a specific project ID."""
    return _call_api("GET", f"/api/projects/{quote(project_id, safe='')}")


@mcp.tool()
def render_status() -> Any:
    """Read current QueueDispatcher status."""
    return _call_api("GET", "/api/render/status")


@mcp.tool()
def render_start(project_id: str, concurrency: int = 3, simulate: bool = False, approve: bool = False) -> Any:
    """Start rendering project_id; requires approve=True (simulate=True runs dry-run)."""
    return _call_api(
        "POST",
        "/api/render/start",
        {"project_id": project_id, "concurrency": int(concurrency), "simulate": bool(simulate)},
        effect=True,
        approve=approve,
    )


@mcp.tool()
def render_stop(approve: bool = False) -> Any:
    """Pause active QueueDispatcher rendering."""
    return _call_api("POST", "/api/render/stop", {}, effect=True, approve=approve)


@mcp.tool()
def project_merge(project_id: str, approve: bool = False) -> Any:
    """Run MasterAssembler or VideoProcessor merge for project_id."""
    return _call_api("POST", f"/api/projects/{quote(project_id, safe='')}/merge", {}, effect=True, approve=approve, timeout=120.0)


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

---

### 8.9. Lộ trình tích hợp đề xuất (4 Pha an toàn — CHƯA KIỂM CHỨNG runtime trên `D:\Muse`)

1. **Pha 1 (Rủi ro gần bằng 0, lợi ích ngay)**:
   - Thêm `muse_studio/core/muse_rpc_bridge.py` (Phần A: `MUSE_QUOTA_JS` + `subscription_to_usage_info`) và nối 6 dòng fast-path vào `D:\Muse\muse_studio\core\account_manager.py` L910–L926.
   - Thay hàm ghép video trong `D:\Muse\muse_studio\core\video_processor.py` L79–L143 bằng `merge_project_videos_v2`.
   - Viết unit test kiểm tra `subscription_to_usage_info()` & `_concat_quote()` trong `muse_studio/tests/`.
2. **Pha 2 (Tăng độ bền tải kết quả & bảo vệ gửi)**:
   - Thêm `muse_rpc_client.js` + Phần B `MuseRpcBridge` làm nhánh **fallback** khi `dl_btn` không xuất hiện trong `D:\Muse\muse_studio\core\headless_muse_client.py` L451, đồng thời ghi `session_id` vào sổ gửi.
   - Thêm `chrome_orphan_guard.py` (`kill_orphan_profile_chrome(..., lease_verified=True)` + `AsyncSendGate`) và `image_shrink.py`.
3. **Pha 3 (Mở rộng tính năng & bảo mật cục bộ)**:
   - Thêm `video_upscale_ai.py` (tích hợp FFmpeg 2K/4K & Real-ESRGAN Vulkan nếu có GPU).
   - Gắn `LocalApiGuardMiddleware` vào `D:\Muse\muse_studio\app.py` và bổ sung `muse_studio/mcp_server.py`.
4. **Pha 4 (Chỉ bật khi cần)**:
   - Tích hợp `browser_launch_profile.py` giữ mặc định `MUSE_BROWSER_MODE=headless`, chỉ chuyển `offscreen` (+ tùy chọn `patchright`) khi `muse.ai` thay đổi chính sách chống headless.
