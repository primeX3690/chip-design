module tb;
    reg clk=0, rst=1;
    reg spi_start=0, uart_start=0, can_start=0;
    reg [7:0] spi_write=8'h96, uart_write=8'ha7;
    reg [10:0] can_id=11'h03;
    reg [3:0] can_length=3;
    reg [63:0] can_write=64'h79ff100000000000;
    wire spi_busy,spi_done,spi_sclk,spi_mosi,spi_cs_n;
    wire [7:0] spi_read,uart_read;
    wire uart_busy,uart_valid,uart_frame_error,uart_tx;
    wire can_tx, can_busy, can_sent, can_valid, can_error, can_arbitration_lost, peer_tx;
    wire [10:0] can_rx_id, received_id;
    wire [3:0] can_rx_length, received_len;
    wire [63:0] can_read, received_data;
    wire peer_busy, peer_sent, peer_valid, peer_error, peer_lost;
    wire spi_miso=spi_mosi, uart_rx=uart_tx, can_rx=can_tx&peer_tx;
    spi_uart_can_peripherals dut(.*);
    classic_can_base #(.BIT_CLOCKS(@CAN_DIV@)) peer (clk,rst,1'b0,can_rx,11'd0,4'd0,64'd0,
        peer_tx,peer_busy,peer_sent,peer_valid,peer_error,peer_lost,received_id,received_len,received_data);
    always #5 clk=!clk;
    reg got_spi=0,got_uart=0,got_can=0,got_ack=0;
    always @(negedge clk) begin
        if (spi_done) begin if (spi_read!=spi_write || !spi_cs_n) $fatal(1,"SPI loopback"); got_spi<=1; end
        if (uart_valid) begin if (uart_read!=uart_write) $fatal(1,"UART loopback"); got_uart<=1; end
        if (uart_frame_error || can_error || peer_error) $fatal(1,"peripheral link error");
        if (peer_valid) begin
            if (received_id!=can_id || received_len!=can_length || received_data!=can_write) $fatal(1,"CAN payload");
            got_can<=1;
        end
        if (can_sent) got_ack<=1;
    end
    initial begin
        repeat (2) @(negedge clk); rst=0;
        spi_start=1; uart_start=1; can_start=1;
        @(negedge clk); spi_start=0; uart_start=0; can_start=0;
        wait(got_spi && got_uart && got_can && got_ack);
        $display("IP_TEST_PASS"); $finish;
    end
    initial begin #(@CAN_DIV@*2000+@UART_DIV@*300+@SPI_DIV@*400); $fatal(1,"peripheral timeout"); end
endmodule
