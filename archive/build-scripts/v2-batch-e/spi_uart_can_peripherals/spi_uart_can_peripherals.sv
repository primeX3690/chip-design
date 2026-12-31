module spi_uart_can_peripherals #(
    parameter integer SPI_DIV=4, UART_DIV=16, CAN_DIV=16,
    parameter integer SPI_MODE=0
) (
    input wire clk, rst,
    input wire spi_start, spi_miso,
    input wire [7:0] spi_write,
    output reg spi_busy, spi_done, spi_sclk, spi_mosi, spi_cs_n,
    output reg [7:0] spi_read,
    input wire uart_start, uart_rx,
    input wire [7:0] uart_write,
    output wire uart_tx,
    output reg uart_busy, uart_valid, uart_frame_error,
    output reg [7:0] uart_read,
    input wire can_start, can_rx,
    input wire [10:0] can_id,
    input wire [3:0] can_length,
    input wire [63:0] can_write,
    output wire can_tx, can_busy,
    output wire can_sent, can_valid, can_error, can_arbitration_lost,
    output wire [10:0] can_rx_id,
    output wire [3:0] can_rx_length,
    output wire [63:0] can_read
);
    localparam CPOL = (SPI_MODE >> 1) & 1;
    localparam CPHA = SPI_MODE & 1;
    localparam SW = SPI_DIV < 2 ? 1 : $clog2(SPI_DIV);
    reg [SW-1:0] spi_divide;
    reg [7:0] spi_x, spi_y;
    reg [2:0] spi_bit;
    always @(posedge clk) begin
        if (rst) begin
            spi_busy<=0; spi_done<=0; spi_sclk<=CPOL; spi_mosi<=0; spi_cs_n<=1; spi_read<=0;
            spi_divide<=0; spi_x<=0; spi_y<=0; spi_bit<=0;
        end else begin
            spi_done<=0;
            if (spi_start && !spi_busy) begin
                spi_busy<=1; spi_cs_n<=0; spi_divide<=0; spi_bit<=0;
                spi_x<=spi_write; spi_y<=0; spi_mosi<=CPHA ? 1'b0 : spi_write[7];
            end else if (spi_busy) begin
                if (spi_divide != SPI_DIV-1) spi_divide<=spi_divide+1'b1;
                else begin
                    spi_divide<=0;
                    spi_sclk<=!spi_sclk;
                    if (spi_sclk == CPOL) begin
                        if (CPHA) spi_mosi<=spi_x[7];
                        else spi_y<={spi_y[6:0],spi_miso};
                    end else begin
                        spi_x<={spi_x[6:0],1'b0};
                        if (CPHA) spi_y<={spi_y[6:0],spi_miso};
                        else spi_mosi<=spi_x[6];
                        if (spi_bit == 7) begin
                            spi_read<=CPHA ? {spi_y[6:0],spi_miso} : spi_y;
                            spi_busy<=0; spi_done<=1; spi_cs_n<=1;
                        end else spi_bit<=spi_bit+1'b1;
                    end
                end
            end
        end
    end

    localparam UW=$clog2(UART_DIV);
    reg [UW-1:0] tx_divide, rx_divide;
    reg [3:0] tx_bits, rx_bits;
    reg [9:0] tx_shift;
    reg [7:0] rx_shift;
    reg rx_sync, rx_meta, rx_active;
    assign uart_tx=tx_shift[0];
    always @(posedge clk) begin
        if (rst) begin
            uart_busy<=0; tx_divide<=0; tx_bits<=0; tx_shift<=10'h3ff;
            uart_read<=0; uart_valid<=0; uart_frame_error<=0;
            rx_sync<=1; rx_meta<=1; rx_active<=0; rx_divide<=0; rx_shift<=0; rx_bits<=0;
        end else begin
            rx_meta<=uart_rx; rx_sync<=rx_meta;
            uart_valid<=0; uart_frame_error<=0;
            if (uart_start && !uart_busy) begin
                tx_shift<={1'b1,uart_write,1'b0}; tx_bits<=10; tx_divide<=UART_DIV-1; uart_busy<=1;
            end else if (uart_busy) begin
                if (tx_divide != 0) tx_divide<=tx_divide-1'b1;
                else begin
                    tx_shift<={1'b1,tx_shift[9:1]}; tx_divide<=UART_DIV-1; tx_bits<=tx_bits-1'b1;
                    if (tx_bits == 1) uart_busy<=0;
                end
            end
            if (!rx_active) begin
                if (!rx_sync) begin rx_active<=1; rx_bits<=0; rx_divide<=UART_DIV/2-1; end
            end else if (rx_divide != 0) rx_divide<=rx_divide-1'b1;
            else begin
                rx_divide<=UART_DIV-1;
                if (rx_bits == 0) begin
                    if (rx_sync) rx_active<=0;
                    else rx_bits<=1;
                end else if (rx_bits <= 8) begin
                    rx_shift<={rx_sync,rx_shift[7:1]}; rx_bits<=rx_bits+1'b1;
                end else begin
                    rx_active<=0; uart_frame_error<=!rx_sync;
                    if (rx_sync) begin uart_valid<=1; uart_read<=rx_shift; end
                end
            end
        end
    end

    classic_can_base #(.BIT_CLOCKS(CAN_DIV)) can_core (
        clk, rst, can_start, can_rx, can_id, can_length, can_write,
        can_tx, can_busy, can_sent, can_valid, can_error, can_arbitration_lost, can_rx_id, can_rx_length, can_read
    );
endmodule

// Classical CAN base-format data frames with CRC15, bit stuffing, ACK and
// arbitration loss/retry. A CAN transceiver supplies the wired-AND bus.
module classic_can_base #(parameter integer BIT_CLOCKS=16) (
    input wire clk, rst, start, rx,
    input wire [10:0] tx_id,
    input wire [3:0] tx_len,
    input wire [63:0] tx_data,
    output reg tx,
    output wire busy,
    output reg sent, valid, error, arbitration_lost,
    output reg [10:0] rx_id,
    output reg [3:0] rx_len,
    output reg [63:0] rx_data
);
    localparam [3:0] IDLE=0, FRAME=1, CRC_STOP=2, ACK=3, ACK_STOP=4, END_FRAME=5, INTERMISSION=6;
    localparam CW=$clog2(BIT_CLOCKS);
    reg [CW-1:0] phase;
    reg [3:0] state, count;
    reg [6:0] bit_index;
    reg [14:0] crc;
    reg [10:0] hold_id, receive_id;
    reg [3:0] hold_len, receive_len;
    reg [63:0] hold_data, receive_data;
    reg pending, transmitting, frame_ok, acked, final_crc, run_bit;
    reg [2:0] run_length;
    wire [6:0] tx_data_end=19+{hold_len,3'b0};
    wire [6:0] rx_data_end=19+{receive_len,3'b0};
    reg tx_payload;
    assign busy=pending || state != IDLE;

    function automatic [14:0] update_crc;
        input [14:0] old;
        input datum;
        begin update_crc={old[13:0],1'b0} ^ ((old[14]^datum) ? 15'h4599 : 15'h0000); end
    endfunction

    always @* begin
        tx_payload=0;
        if (bit_index>=1 && bit_index<=11) tx_payload=hold_id[11-bit_index];
        else if (bit_index>=15 && bit_index<=18) tx_payload=hold_len[18-bit_index];
        else if (bit_index>=19 && bit_index<tx_data_end) tx_payload=hold_data[63-(bit_index-19)];
        else if (bit_index>=tx_data_end && bit_index<tx_data_end+15) tx_payload=crc[14-(bit_index-tx_data_end)];
    end

    always @(posedge clk) begin
        if (rst) begin
            phase<=0; state<=IDLE; count<=0; bit_index<=0; crc<=0; tx<=1;
            hold_id<=0; hold_len<=0; hold_data<=0; receive_id<=0; receive_len<=0; receive_data<=0;
            pending<=0; transmitting<=0; frame_ok<=0; acked<=0; final_crc<=0; run_bit<=0; run_length<=0;
            sent<=0; valid<=0; error<=0; arbitration_lost<=0; rx_id<=0; rx_len<=0; rx_data<=0;
        end else begin
            sent<=0; valid<=0; error<=0; arbitration_lost<=0;
            if (start && !pending) begin
                if (tx_len<=8) begin pending<=1; hold_id<=tx_id; hold_len<=tx_len; hold_data<=tx_data; end
                else error<=1;
            end
            if (state == IDLE) begin
                phase<=0; tx<=1;
                if (!rx || pending) begin
                    state<=FRAME; bit_index<=0; crc<=0; count<=0; receive_id<=0; receive_len<=0; receive_data<=0;
                    frame_ok<=1; acked<=0; final_crc<=0; run_length<=0;
                    transmitting<=rx && pending;
                    tx<=!(rx && pending);
                    phase<=1;
                end
            end else begin
                phase<=phase == BIT_CLOCKS-1 ? 0 : phase+1'b1;
                if (phase == 0) begin
                    tx<=1;
                    if (state == FRAME && transmitting) tx<=run_length == 5 ? !run_bit : tx_payload;
                    else if (state == ACK && !transmitting && frame_ok) tx<=0;
                end
                if (phase == BIT_CLOCKS/2) begin
                    case (state)
                      FRAME: begin
                          run_bit<=rx;
                          run_length<=run_length == 0 || rx != run_bit ? 1 : run_length+1'b1;
                          if (transmitting && tx && !rx && bit_index<=12 && run_length!=5) begin
                              transmitting<=0; arbitration_lost<=1;
                          end else if (transmitting && rx!=tx) begin
                              transmitting<=0; frame_ok<=0; error<=1; state<=INTERMISSION; count<=0;
                          end
                          if (run_length == 5) begin
                              if (rx == run_bit) begin frame_ok<=0; error<=1; state<=INTERMISSION; count<=0; end
                              else if (final_crc) state<=CRC_STOP;
                          end else begin
                              if (bit_index<rx_data_end) crc<=update_crc(crc,rx);
                              if (bit_index>=1 && bit_index<=11) receive_id<={receive_id[9:0],rx};
                              if (bit_index>=15 && bit_index<=18) receive_len<={receive_len[2:0],rx};
                              if (bit_index>=19 && bit_index<rx_data_end) receive_data[63-(bit_index-19)]<=rx;
                              if (((bit_index==0 || (bit_index>=12 && bit_index<=14)) && rx) ||
                                  (bit_index==18 && {receive_len[2:0],rx}>8)) begin
                                  frame_ok<=0; error<=1; state<=INTERMISSION; count<=0;
                              end
                              if (bit_index>=rx_data_end) begin
                                  if (rx != crc[14-(bit_index-rx_data_end)]) frame_ok<=0;
                                  if (bit_index == rx_data_end+14) begin
                                      final_crc<=1;
                                      if (run_length!=4 || rx!=run_bit) state<=CRC_STOP;
                                  end
                              end
                              bit_index<=bit_index+1'b1;
                          end
                      end
                      CRC_STOP: begin
                          if (!rx) begin frame_ok<=0; error<=1; state<=INTERMISSION; count<=0; end
                          else state<=ACK;
                      end
                      ACK: begin acked<=!rx; state<=ACK_STOP; end
                      ACK_STOP: begin
                          if (!rx) frame_ok<=0;
                          state<=END_FRAME; count<=0;
                      end
                      END_FRAME: begin
                          if (!rx) frame_ok<=0;
                          if (count == 6) begin
                              if (frame_ok && rx && !transmitting) begin
                                  valid<=1; rx_id<=receive_id; rx_len<=receive_len; rx_data<=receive_data;
                              end else if (frame_ok && rx && acked && transmitting) begin
                                  sent<=1; pending<=0;
                              end else error<=1;
                              transmitting<=0; state<=INTERMISSION; count<=0;
                          end else count<=count+1'b1;
                      end
                      default: begin
                          if (!rx) count<=0;
                          else if (count==2) state<=IDLE;
                          else count<=count+1'b1;
                      end
                    endcase
                end
            end
        end
    end
endmodule
