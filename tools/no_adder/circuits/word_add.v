// Pre-mapping check: a behavioural +1 is a word add.
module word_add (input wire [7:0] a, output wire [7:0] y);
    assign y = a + 8'd1;
endmodule
